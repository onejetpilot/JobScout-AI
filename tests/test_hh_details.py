import json
from uuid import uuid4

import pytest

from app.config import engine
from app.db import one, query
from app.hh_details import HhDetailError, parse_page, retry_after
from app.importer import ingest
from test_v01 import db_client


def test_data_products_group(db_client):
    from app.agent_jobs import query_plan, store_page
    from app.market import direction
    from app.db import rows
    from app.main import filter_vacancies
    from app.hybrid import ANALYST_QUERIES, match_title

    assert filter_vacancies({"profile": "3"})[1]["profile"] == 3
    assert direction({"profiles": [2, 3]}, broad=True) == 3
    assert direction({"title": "Product Owner (DWH)"}) == 3
    assert direction({"title": "Product Manager"}) == 2
    assert direction({"title": "Бизнес аналитик (DWH)"}) == 3
    assert direction({"title": "Data Product Analyst / Data Business Analyst"}) == 3
    assert match_title("Системный аналитик (Customer Data Platform)")
    assert not match_title("Аналитик данных")
    assert not match_title("Бизнес-аналитик финансовых продуктов")
    assert not match_title("Product Analyst", ["Analytics Engineer"])
    with engine.begin() as c:
        profiles = rows(c, "SELECT * FROM search_profiles WHERE enabled ORDER BY id")
        plan = query_plan(profiles)
        assert {p["profile"] for p in plan} == {1, 2, 3}
        hybrid = [p["phrase"] for p in plan if p["profile"] == 3]
        assert set(ANALYST_QUERIES).issubset(hybrid)
        assert "Data Product Manager" in hybrid and "владелец платформы данных" in hybrid
        assert all(direction({"title": phrase}) == 3 for phrase in hybrid)
        run = one(c, "INSERT INTO search_runs(adapter,status) VALUES ('hh_browser_search','OK') RETURNING id")
        key = str(uuid4().int % 10**16)
        links = {key: f"https://hh.ru/vacancy/{key}"}
        assert store_page(c, run["id"], 2, links)["new"] == 1
        assert store_page(c, run["id"], 3, links)["new"] == 0
        assert query(c, """SELECT profile_id FROM vacancy_profiles vp JOIN vacancies v
            ON vp.vacancy_id=v.id WHERE v.external_id=:key ORDER BY profile_id""", key=key).scalars().all() == [2, 3]
        c.rollback()


def test_hh_public_page_extracts_only_content():
    metadata = json.dumps({
        "@type": "JobPosting", "title": "Инженер данных", "datePosted": "2026-12-14T10:26:10+03:00",
        "identifier": {"value": "12"}, "hiringOrganization": {"name": "Учебная компания"},
        "jobLocation": {"address": {"addressLocality": "Мытищи", "addressRegion": "Московская область"}},
    }, ensure_ascii=False)
    body = f"""<script type="application/ld+json">{metadata}</script>
      <div data-qa="vacancy-description"><p>Разработка и поддержка ETL. Оптимизация SQL и мониторинг обработки.</p>
      <script>alert("ignore")</script></div><span data-qa="vacancy-experience">1–3 года</span>
      <span data-qa="skills-element">SQL</span>"""
    result = parse_page(body, "12")
    assert result["employer_name"] == "Учебная компания"
    assert result["area"] == "Мытищи" and result["area_region"] == "Московская область"
    assert result["experience"] == "1–3 года"
    assert result["published_at"].isoformat() == "2026-12-14T10:26:10+03:00"
    assert result["skills"] == ["SQL"] and "alert" not in result["description"]
    with pytest.raises(HhDetailError, match="другим номером"):
        parse_page(body, "13")
    assert retry_after("120") == 120


def test_auto_fetch_background(db_client, monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from app import hh_worker
    from app.config import settings

    external = str(uuid4().int % 10**20)
    url = f"https://hh.ru/vacancy/{external}"
    text = "Синтетическое описание: создавать ETL и оптимизировать сложные запросы PostgreSQL."
    with engine.begin() as conn:
        ingest(conn, "manual", f"auto-{external}", [{"external_id": external, "canonical_url": url}], [])
    called = []
    @contextmanager
    def fake_browser(*args, **kwargs):
        yield SimpleNamespace(pages=[object()])
    def fetch(page, external_id):
        called.append(external_id)
        return "ACTIVE", {"title": "Инженер", "description": text, "skills": ["PostgreSQL"]}
    monkeypatch.setattr(settings, "hh_browser_allowed", True)
    monkeypatch.setattr(hh_worker, "browser_session", fake_browser)
    monkeypatch.setattr(hh_worker, "read_card", fetch)
    # Only claim this fixture when a previous run left other cards in the test database.
    monkeypatch.setattr(hh_worker, "ELIGIBLE_CARD_SQL",
                        hh_worker.ELIGIBLE_CARD_SQL + f" AND v.external_id='{external}'")
    original = hh_worker.preferences
    def options(c,key,default):
        return {"auto_details": enabled} if key == "hh_browser_options" else original(c,key,default)
    monkeypatch.setattr(hh_worker,"preferences",options)
    enabled = False
    hh_worker.tick_hh_details()
    assert not called
    enabled = True
    hh_worker.tick_hh_details()
    with engine.connect() as conn:
        data = one(conn, """
            SELECT v.description,f.status FROM vacancies v JOIN hh_detail_fetches f ON f.vacancy_id=v.id
            WHERE v.external_id=:external
            """, external=external)
        assert data["description"] == text and data["status"] == "READY"
    hh_worker.tick_hh_details()
    assert called.count(external) == 1


@pytest.mark.parametrize("stop_reason,expected", [
    ("complete", ["READY"] * 5),
    ("shutdown", ["READY"]),
    ("BLOCKED", ["READY", "BLOCKED"]),
    ("RETRY", ["READY", "RETRY"]),
])
def test_card_batch_reuses_browser_and_stops(monkeypatch, stop_reason, expected):
    from contextlib import contextmanager, nullcontext
    from types import SimpleNamespace
    from app import hh_worker as worker

    sessions, saved = [], []
    page = object()
    @contextmanager
    def browser(*args, **kwargs):
        sessions.append("opened")
        yield SimpleNamespace(pages=[page])
        sessions.append("closed")

    def read(tab, external):
        assert tab is page and external == str(len(saved))
        if saved and stop_reason in ("BLOCKED", "RETRY"):
            raise HhDetailError(stop_reason, "Ошибка", 600)
        return "ACTIVE", {}

    conn = SimpleNamespace(commit=lambda: None, rollback=lambda: None)
    monkeypatch.setattr(worker.settings, "hh_browser_allowed", True)
    monkeypatch.setattr(worker, "engine", SimpleNamespace(connect=lambda: nullcontext(conn)))
    monkeypatch.setattr(worker, "one", lambda c, sql, **kw: {"ok": True} if "pg_try" in sql else None)
    monkeypatch.setattr(worker, "query", lambda *args, **kwargs: None)
    monkeypatch.setattr(worker, "preferences", lambda *args: {"auto_details":True})
    monkeypatch.setattr(worker, "claim", lambda c: {"external_id": str(len(saved)), "status_only": False})
    monkeypatch.setattr(worker, "browser_session", browser)
    monkeypatch.setattr(worker, "read_card", read)
    monkeypatch.setattr(worker, "CARD_INTERVAL_SECONDS", 0)
    monkeypatch.setattr(worker, "save_check", lambda c, row, **kw: saved.append(kw.get("status", "READY")))
    worker.tick_hh_details(lambda: stop_reason == "shutdown" and bool(saved))
    assert saved == expected
    assert sessions == ["opened", "closed"]


def test_playwright_search_archive_and_persistent_session(tmp_path):
    from app.browser_agent import demo_check

    result = demo_check(tmp_path / "profile")
    assert result == {"found": 2, "parsed": 1, "archived": 1, "session": True}


def test_rendered_demo_writes_to_test_database(db_client, tmp_path):
    from app.browser_agent import DEMO, browser_session, read_card, search_cards
    from app.db import query

    with browser_session(tmp_path / "profile", demo=True) as context:
        page = context.pages[0]
        links = search_cards(page, DEMO + "/search/vacancy", demo=True)
        state, fields = read_card(page, "900000001", demo=True)
    assert state == "ACTIVE"
    assert fields["employment_type"] == "Полная занятость"
    assert "Проектировать ETL" in fields["responsibilities"]
    with engine.begin() as conn:
        card = fields | {"external_id": "900000001", "canonical_url": links["900000001"]}
        ingest(conn, "hh_browser", str(uuid4()), [card], [])
        ingest(conn, "hh_browser", str(uuid4()), [card], [])
        matches = query(conn, "SELECT title, requirements FROM vacancies WHERE external_id='900000001'").all()
    assert len(matches) == 1 and "SQL и Python" in matches[0].requirements


def test_browser_stops_at_challenge_and_missing_page(tmp_path, monkeypatch):
    from app import browser_agent

    monkeypatch.setitem(browser_agent.DEMO_PAGES, "/challenge", "<title>CAPTCHA</title>")
    monkeypatch.setitem(browser_agent.DEMO_PAGES, "/vacancy/888", "<p>Вам недоступна эта вакансия. Войдите как пользователь</p>")
    monkeypatch.setitem(browser_agent.DEMO_PAGES, "/vacancy/900000001", browser_agent.DEMO_CARD.split('<a data-qa=')[0])
    with browser_agent.browser_session(tmp_path / "profile", demo=True) as context:
        page = context.pages[0]
        assert browser_agent.read_card(page,"888",demo=True) == ("DENIED", {})
        assert browser_agent.read_card(page,"900000001",demo=True)[0] == "ACTIVE"
        with pytest.raises(HhDetailError) as challenge:
            browser_agent.read_page(page, browser_agent.DEMO + "/challenge", demo=True)
        assert challenge.value.status == "BLOCKED"
        with pytest.raises(HhDetailError) as missing:
            browser_agent.read_page(page, browser_agent.DEMO + "/unknown", demo=True)
        assert missing.value.status == "UNAVAILABLE"
        with pytest.raises(HhDetailError, match="вне разрешённого"):
            browser_agent.read_page(page, "https://outside.invalid", demo=True)
        

def test_restricted_vacancy_in_extension_and_worker(tmp_path):
    from pathlib import Path
    from app import browser_agent

    script = Path("app/static/hh-extension/worker.js").read_text("utf8").split("async function openAndSave")[0]
    body = "<h1>У вас нет доступа к этой вакансии</h1><p>Работодатель ограничил доступ к вакансии</p>"
    with browser_agent.browser_session(tmp_path / "restricted", demo=True) as context:
        page = context.pages[0]
        page.route("https://hh.ru/vacancy/*", lambda route: route.fulfill(
            status=403,content_type="text/html; charset=utf-8",
            body=body if route.request.url.endswith("/123") else "<h1>Эта страница доступна не всем</h1>"))
        assert browser_agent.read_card(page,"123")==("ARCHIVED",{})
        assert page.evaluate(script + '\ncapture("123")') == {"state":"ARCHIVED","archive_marker":"vacancy-restricted"}
        with pytest.raises(HhDetailError) as error:
            browser_agent.read_card(page,"124")
        assert error.value.status=="BLOCKED"
        assert (page.evaluate(script + '\ncapture("124")') or {}).get("state") != "ARCHIVED"


def test_wait_for_delayed_results_and_pager(tmp_path):
    from app import browser_agent
    with browser_agent.browser_session(tmp_path / "delayed", demo=True) as context:
        page = context.pages[0]
        body = """<h1>Найдено 73 вакансии</h1><main></main><script>
        function add(a,b) {
          for (let i=a;i<b;i++) document.querySelector('main').insertAdjacentHTML('beforeend',
            '<a data-qa="serp-item__title" href="/vacancy/'+(100+i)+'">Product</a>');
        }
        add(0,20);
        setTimeout(()=>{add(20,50);document.body.insertAdjacentHTML('beforeend',
          '<a data-qa="pager-next" href="?page=1">Далее</a>')},350);
        </script>"""
        page.route("https://hh.ru/search/vacancy", lambda route: route.fulfill(
            status=200,content_type="text/html; charset=utf-8",body=body))
        cards, following = browser_agent.search_page(page, "https://hh.ru/search/vacancy")
        assert len(cards) == 50 and "149" in cards
        assert following == "https://hh.ru/search/vacancy?page=1"


def test_browser_follows_visible_next_page(tmp_path, monkeypatch):
    from app import browser_agent
    monkeypatch.setitem(browser_agent.DEMO_PAGES, "/search/vacancy",
                        '<a data-qa="serp-item__title" href="/vacancy/100">First</a><a data-qa="pager-next" href="?page=1">Далее</a><a href="/vacancy/999">Рекомендация</a>')
    monkeypatch.setitem(browser_agent.DEMO_PAGES, "/search/vacancy?page=1", '<a data-qa="serp-item__title" href="/vacancy/101">Second</a>')
    with browser_agent.browser_session(tmp_path / "profile", demo=True) as context:
        pages = list(browser_agent.listings(context.pages[0], browser_agent.DEMO + "/search/vacancy", demo=True))
    assert pages == [{"100":"https://hh.ru/vacancy/100"},{"101":"https://hh.ru/vacancy/101"}]
    pager = '<nav data-qa="pager-block"><a data-qa="pager-page" href="?page=0">1</a><a data-qa="pager-page" href="?page=1">2</a></nav>'
    monkeypatch.setitem(browser_agent.DEMO_PAGES, "/search/vacancy", '<a data-qa="serp-item__title" href="/vacancy/100">First</a>' + pager)
    monkeypatch.setitem(browser_agent.DEMO_PAGES, "/search/vacancy?page=1", '<a data-qa="serp-item__title" href="/vacancy/101">Second</a>' + pager)
    with browser_agent.browser_session(tmp_path / "numbered", demo=True) as context:
        assert list(browser_agent.listings(context.pages[0], browser_agent.DEMO + "/search/vacancy", demo=True)) == pages
    monkeypatch.setitem(browser_agent.DEMO_PAGES, "/search/vacancy",
                        '<h1>Ничего не нашлось</h1><a href="/vacancy/999">Рекомендация</a>')
    with browser_agent.browser_session(tmp_path / "empty", demo=True) as context:
        assert browser_agent.search_page(context.pages[0], browser_agent.DEMO + "/search/vacancy", demo=True) == ({}, None)


def test_search_resumes_and_uses_every_saved_query(db_client, monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from urllib.parse import parse_qs, urlsplit
    from app import agent_jobs
    from app.config import settings
    from app.db import encode, query

    phrases = [f"Тест {i}" for i in range(8)]
    first = str(uuid4().int % 10**20)
    second = str(uuid4().int % 10**20)
    def fake_search(_, url):
        args = parse_qs(urlsplit(url).query)
        assert args["search_field"] == ["name"]
        assert args["text"][0] in [f"NAME:({phrase})" for phrase in phrases]
        if "page" in args:
            return {second:f"https://hh.ru/vacancy/{second}"}, None
        return {first:f"https://hh.ru/vacancy/{first}"}, url + "&page=1"
    @contextmanager
    def fake_browser(*args,**kwargs):
        yield SimpleNamespace(pages=[object()])
    monkeypatch.setattr(settings,"hh_browser_allowed",True)
    monkeypatch.setattr(agent_jobs,"browser_session",fake_browser)
    monkeypatch.setattr(agent_jobs,"search_page",fake_search)
    monkeypatch.setattr(agent_jobs,"displayed_result_count",lambda _: 2)
    with engine.begin() as c:
        cursor = {"plan":agent_jobs.query_plan([{"id":1,"queries":phrases,"filters":{}}]),
                  "index":0,"url":None,"visited":[]}
        ident=one(c,"""
            INSERT INTO search_runs(adapter,status,browser_cursor)
            VALUES ('hh_browser_search','RUNNING',CAST(:json AS jsonb)) RETURNING id
            """,json=encode(cursor))["id"]
    with engine.connect() as c:
        for expected_pages in range(1,33):
            run=one(c,"SELECT * FROM search_runs WHERE id=:id",id=ident)
            totals=agent_jobs.search_live(c,run,[1])
            assert totals["pages"]==expected_pages
    assert totals["finished_queries"]==16 and totals["found"]==2 and totals["new"]==2
    assert totals["audit_mismatches"] == 0 and totals["audit_unknown"] == 0
    with engine.begin() as c:
        assert query(c,"SELECT count(*) FROM browser_search_hits WHERE run_id=:id",id=ident).scalar()==2
        query(c,"UPDATE search_runs SET status='OK',finished_at=now() WHERE id=:id",id=ident)


def test_result_count_parsing():
    from app.browser_agent import parse_result_count

    assert parse_result_count("Найдено 1 234 вакансии") == 1234
    assert parse_result_count("21 вакансия") == 21
    assert parse_result_count("Вакансии по запросу") is None


def test_moscow_and_region_uses_both_area_ids():
    from urllib.parse import parse_qs, urlsplit
    from app.search_urls import search_url

    params = parse_qs(urlsplit(search_url("SQL", {"region": "Москва и Московская область", "remote": False})).query)
    assert params["area"] == ["1", "2019"]
    assert params["text"] == ["NAME:(SQL)"] and params["search_field"] == ["name"]
    assert "work_format" not in params
    remote = parse_qs(urlsplit(search_url("SQL", {"area_id":"2"}, remote=True)).query)
    assert "area" not in remote and remote["work_format"] == ["REMOTE"]
    assert parse_qs(urlsplit(search_url("SQL", {"area_id":"2"})).query)["area"] == ["1","2019"]


@pytest.mark.parametrize("city,region,fmt,expected", [
    ("Москва", None, "В офисе", False), ("Химки", None, "Гибрид", False),
    ("деревня", "Московская область", None, False),
    ("Казань", None, "Удалённо или гибрид", False),
    ("Омск", None, "Гибрид", True), ("Тула", None, "На месте работодателя", True),
    (None, None, None, False),
])
def test_geography(city,region,fmt,expected):
    from app.geography import outside_scope
    assert outside_scope(dict(area=city,area_region=region,work_format=fmt)) is expected


def test_prune_after_enrichment(db_client):
    from app.agent_jobs import store_page, audit_page
    from app.geography import outside_scope
    assert not outside_scope(dict(area="Омск", description="Возможность удаленной работы."))
    assert not outside_scope(dict(area="Омск", description="Возможен удаленный или гибридный формат работы"))
    assert outside_scope(dict(area="Омск", description="Только частично удаленная работа"))
    assert outside_scope(dict(area="Омск", description="Удалённый и гибридный формат работы не рассматриваем"))
    assert outside_scope(dict(area="Омск", description="Удаленка не рассматривается."))
    with engine.begin() as c:
        run = one(c,"INSERT INTO search_runs(adapter,status) VALUES ('hh_browser_search','OK') RETURNING id")["id"]
        ids = [str(uuid4().int % 10**17) for _ in range(2)]
        links = {key: f"https://hh.ru/vacancy/{key}" for key in ids}
        assert store_page(c,run,1,links)["new"] == 2
        audit_page(c,run,0,links,2,{},True)
        assert not store_page(c,run,1,{ids[1]:links[ids[1]]},remote=True)["new"]
        cards = [dict(external_id=k,canonical_url=u,area="Казань",title="Аналитик",description="Данные") for k,u in links.items()]
        assert ingest(c,"hh_browser",str(uuid4()),cards,[])["excluded"] == 1
        for table in ("vacancies","browser_search_hits","browser_query_hits"):
            assert query(c,f"SELECT external_id FROM {table} WHERE external_id=ANY(:ids)",ids=ids).scalars().all() == ids[1:]
        c.rollback()


def test_known_cards_are_not_rechecked(db_client):
    from app import agent_jobs, hh_worker
    ext = str(uuid4().int % 10**20)
    url = f"https://hh.ru/vacancy/{ext}"
    with engine.connect() as c:
        query(c, "UPDATE vacancies SET availability_status='ARCHIVED'")
        ingest(c,"manual",ext,[dict(external_id=ext,canonical_url=url,description="Saved")],[])
        run = one(c,"INSERT INTO search_runs(adapter,status) VALUES ('hh_browser_search','RUNNING') RETURNING id")
        assert agent_jobs.store_page(c,run["id"],1,{ext:url})["skipped"] == 1
        assert one(c,"SELECT title FROM vacancies WHERE external_id=:ext",ext=ext)["title"] is None
        assert hh_worker.claim(c) is None
        query(c,"UPDATE vacancies SET description=NULL WHERE external_id=:ext",ext=ext)
        assert hh_worker.claim(c) is None


def test_check_button_requires_csrf_and_wakes_worker(db_client, monkeypatch):
    from threading import Event
    from app.main import app, settings
    from app import hh_worker

    wake = Event()
    monkeypatch.setattr(app.state, "check_wake", wake, raising=False)
    monkeypatch.setattr(settings, "hh_browser_allowed", True)
    monkeypatch.setattr(settings, "run_scheduler", True)
    monkeypatch.setattr(hh_worker, "resume_checks", lambda conn: 2)
    monkeypatch.setattr("app.main.queue_status", lambda conn: {
        "check_running": False, "check_due": True, "check_waiting": False})
    db_client.get("/health")
    assert db_client.post("/checks/start", data={"csrf": "bad"}).status_code == 403
    assert not wake.is_set()
    res = db_client.post("/checks/start", data={"csrf": db_client.cookies["scout_csrf"]},
                         headers={"Accept": "application/json"})
    assert "Запуск" in res.json()["message"] and wake.is_set()


def test_resume_preserves_hh_pause_and_recovers_stale_checks(db_client, monkeypatch):
    from app.main import queue_status, settings
    from app.hh_worker import resume_checks, claim
    from app.talent import set_preference, preferences

    monkeypatch.setattr(settings, "hh_browser_allowed", True)
    monkeypatch.setattr(settings, "run_scheduler", True)
    with engine.connect() as conn:
        set_preference(conn, "hh_browser_options", {"paused": True, "schedule": False})
        ids = []
        for state, minutes in [("BLOCKED", 10), ("RUNNING", 10), ("RUNNING", 0), ("RETRY", 10)]:
            ext = str(uuid4().int % 10**20)
            record = one(conn, """INSERT INTO vacancies(external_id,canonical_url)
                         VALUES(:ext,:url) RETURNING id""", ext=ext, url=f"https://hh.ru/vacancy/{ext}")
            ids.append(record["id"])
            query(conn, """INSERT INTO hh_detail_fetches(vacancy_id,external_id,status,started_at,next_retry_at,message,initial_load)
                VALUES(:id,:ext,:state,now()-make_interval(mins=>:minutes),now()+interval '1 hour','HTTP 403',true)
                """, id=record["id"], ext=ext, state=state, minutes=minutes)
        resume_checks(conn)
        assert preferences(conn, "hh_browser_options", {}) == {"paused": False, "schedule": False}
        assert "403" in queue_status(conn)["reason"]
        assert claim(conn) is None
        states = query(conn, """SELECT status,next_retry_at>now() FROM hh_detail_fetches
                          WHERE vacancy_id=ANY(:ids) ORDER BY vacancy_id""", ids=ids).all()
        assert states == [("BLOCKED", True), ("RETRY", False), ("RUNNING", True), ("RETRY", True)]


def test_hh_schedule_prioritizes_new_and_preserves_limits(db_client, monkeypatch):
    from app import agent_jobs, hh_worker as worker
    from app.talent import set_preference
    from app.main import queue_status, settings

    monkeypatch.setattr(settings,"hh_browser_allowed",True)
    monkeypatch.setattr(settings,"run_scheduler",True)
    with engine.connect() as c:
        query(c,"UPDATE hh_detail_fetches SET force_check=false,status='READY'")
        query(c,"UPDATE vacancies SET availability_status='ARCHIVED'")
        query(c,"DELETE FROM app_settings WHERE key IN ('hh_403_interval','hh_recheck_last','hh_auto_status_last','hh_network_failures','hh_last_card')")
        query(c,"UPDATE search_runs SET browser_retry_at=NULL")
        cards = []
        for _ in range(3):
            ext = str(uuid4().int % 10**20)
            url = f"https://hh.ru/vacancy/{ext}"
            ingest(c,"manual",ext,[{"external_id":ext,"canonical_url":url,"title":"Test","description":"Test vacancy" if len(cards)<2 else None}],[])
            cards.append(one(c,"SELECT id,external_id,canonical_url FROM vacancies WHERE external_id=:ext",ext=ext))
        old, fresh, new = cards
        query(c,"UPDATE vacancies SET availability_status='ACTIVE',last_checked_at=now() WHERE id=ANY(:ids)",
              ids=[old["id"],fresh["id"]])
        query(c,"UPDATE vacancies SET last_checked_at=now()-interval '4 days' WHERE id=:id",id=old["id"])
        run = one(c,"INSERT INTO search_runs(adapter,status) VALUES ('hh_browser_search','RUNNING') RETURNING id")
        links = {x["external_id"]:x["canonical_url"] for x in (old,fresh)}
        assert agent_jobs.store_page(c,run["id"],1,links)["rechecks"] == 0
        worker.resume_checks(c)
        assert one(c,f"SELECT {worker.PRIMARY_PENDING_SQL} AS pending")["pending"]
        assert worker.claim(c) is None
        query(c,"UPDATE search_runs SET status='QUEUED' WHERE id=:id",id=run["id"])
        assert worker.claim(c) is None
        query(c,"UPDATE search_runs SET status='OK' WHERE adapter='hh_browser_search'")
        query(c,"UPDATE vacancies SET description='Already imported' WHERE id=:id",id=new["id"])
        set_preference(c,"hh_last_card",True)
        query(c,"UPDATE app_settings SET updated_at=clock_timestamp()-interval '9 seconds' WHERE key='hh_last_card'")
        assert worker.claim(c) is None
        query(c,"UPDATE app_settings SET updated_at=clock_timestamp()-interval '10 seconds' WHERE key='hh_last_card'")
        assert worker.claim(c)["vacancy_id"] == new["id"]
        query(c,"UPDATE vacancies SET availability_status='ARCHIVED' WHERE id=:id",id=new["id"])
        assert not one(c,f"SELECT {worker.PRIMARY_PENDING_SQL} AS pending")["pending"]
        assert worker.claim(c) is None
        query(c,"UPDATE search_runs SET status='OK' WHERE adapter='hh_browser_search'")
        set_preference(c,"hh_recheck_last",True)
        assert worker.claim(c) is None
        query(c,"UPDATE app_settings SET updated_at=now()-interval '121 seconds' WHERE key='hh_recheck_last'")
        assert worker.after_forbidden(c,3600) == 3600
        assert worker.after_forbidden(c,3600) == 7200
        assert worker.after_forbidden(c,20000) == 20000
        worker.record_access(c)
        assert worker.claim(c) is None
        assert not queue_status(c)["check_waiting"]
        assert queue_status(c)["pending_count"] == 0
        query(c,"UPDATE app_settings SET updated_at=now()-interval '6 minutes' WHERE key='hh_last_access'")
        # Even after the delay, old ACTIVE vacancies are never queued.
        assert worker.claim(c) is None


def test_recovery_after_successful_pages(db_client):
    from app import hh_worker as w
    with engine.connect() as c:
        query(c,"DELETE FROM app_settings WHERE key='hh_403_interval'")
        assert w.after_forbidden(c,7200) == 7200
        w.record_access(c)
        def interval():
            return one(c,f"SELECT extract(epoch from (({w.SLOW_UNTIL_SQL})-now())) AS seconds")["seconds"]
        assert interval() == 60
        for expected in (60,30,30,15,15,8,8,6):
            w.record_success(c)
            assert interval() == expected
        assert w.after_forbidden(c,3600) == 7200
        assert interval() == 120


def test_description_preserves_headings_lists_and_text():
    from app.description import description_blocks
    from app.hh_details import clean_html

    content = clean_html('<p>Нужен <strong>инженер</strong> данных.</p><p>Обязанности:</p><ul>'
                         '<li>Поддерживать SQL.</li><li>Писать тесты.</li></ul>'
                         '<p>Условия: Гибрид.</p><script>ignore()</script>')
    assert description_blocks(content) == [
        ("paragraph", "Нужен инженер данных."),
        ("heading", "Обязанности"),
        ("list", ["Поддерживать SQL.", "Писать тесты."]),
        ("heading", "Условия"),
        ("paragraph", "Гибрид."),
    ]


def test_live_browser_cannot_start_without_access(monkeypatch, tmp_path):
    from app.browser_agent import browser_session
    from app.config import settings

    monkeypatch.setattr(settings, "hh_browser_allowed", False)
    with pytest.raises(HhDetailError, match="доступ"):
        with browser_session(tmp_path):
            pytest.fail("The live session must be disabled.")
