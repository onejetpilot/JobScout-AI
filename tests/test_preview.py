from uuid import uuid4
from threading import Thread
from time import sleep

import pytest
import uvicorn

from playwright.sync_api import sync_playwright
from app.config import engine
from app.db import one
from app.talent import preferences
from test_v01 import db_client


@pytest.fixture
def preview_server(db_client):
    server = uvicorn.Server(uvicorn.Config(db_client.app, host="127.0.0.1", port=0,
                                            lifespan="off", access_log=False))
    thread = Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            sleep(.05)
        assert server.started
        yield "http://127.0.0.1:" + str(server.servers[0].sockets[0].getsockname()[1])
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_preview_workspace(db_client, preview_server):
    marker = uuid4().hex
    path = "/vacancies?ui=preview&q=" + marker
    with engine.begin() as conn:
        saved = preferences(conn, "filters:/vacancies", {})
        for i in range(32):
            ext = str(uuid4().int % 10**18)
            one(conn, """INSERT INTO vacancies(external_id,canonical_url,title,area,employer_name,salary_from,currency)
                VALUES (:ext,:url,:title,:area,:employer,:pay,'RUB') RETURNING id""",
                ext=ext,url="https://hh.ru/vacancy/"+ext,title="Инженер " + marker + str(i),
                area="Москва 37.500000, 55.744444",employer="Компания " + "А"*180,pay=200000+i)
    assert 'screens.css' in db_client.get("/vacancies?page=1").text
    errors = []
    with sync_playwright() as w:
        browser = w.chromium.launch()
        p = browser.new_page(viewport={"width":1366,"height":768})
        p.set_default_timeout(4500)
        p.on("pageerror", lambda e: errors.append(str(e)))
        p.goto(preview_server+path)
        assert p.locator("tbody tr").count()==30
        assert "37.500000" not in p.locator(".company small").first.inner_text()
        p.click("#theme")
        p.click("#columns")
        p.check("#dense")
        p.locator("#choices input").first.uncheck()
        p.click("#view .primary")
        p.reload()
        assert p.locator("html").get_attribute("data-theme")=="dark"
        assert p.locator("html").get_attribute("data-dense")=="true"
        assert not p.locator("th[data-col=company]").is_visible()
        p.click("#columns")
        p.click("#defaults")
        p.click("#view .primary")
        p.locator(".info").first.click()
        assert p.locator("tr.extra").count()==1
        p.check("#all")
        assert p.locator(".card-select:checked").count()==30
        p.select_option("#bulk select","hide")
        p.click("#bulk .primary")
        p.click("#confirm [value=cancel]")
        p.click("#clear")
        p.locator(".skip-action button").first.click()
        p.wait_for_selector(".decision-feedback button")
        assert p.locator("[data-total]").inner_text()=="31"
        p.click(".decision-feedback button")
        p.locator('[data-total]:text-is("32")').wait_for()
        p.locator(".card-select").first.check()
        p.select_option("#bulk select","favorite")
        p.click("#bulk .primary")
        p.wait_for_selector(".fav[aria-pressed=true]")
        assert p.locator("[data-total]").inner_text()=="32"
        p.click(".pagination [aria-label=Далее]")
        p.wait_for_url("**&page=2")
        assert p.locator("tbody tr").count()==2
        p.click("[data-sort]")
        p.wait_for_url("**sort=salary")
        assert p.locator("tbody tr").count()==30
        assert not errors
        browser.close()
    with engine.connect() as conn:
        assert preferences(conn,"filters:/vacancies",{}) == saved


def test_dashboard_search_controls(preview_server, monkeypatch):
    from app.config import settings
    from app.db import query, encode
    monkeypatch.setattr(settings, "hh_browser_allowed", True)
    with engine.begin() as conn:
        query(conn, "UPDATE search_runs SET status='STOPPED', browser_retry_at=NULL WHERE adapter='hh_browser_search'")
        query(conn, "UPDATE hh_detail_fetches SET next_retry_at=NULL WHERE status='BLOCKED'")
    with sync_playwright() as w:
        browser = w.chromium.launch()
        p = browser.new_page(viewport={"width":1280,"height":800})
        p.set_default_timeout(6500)
        errors = []
        p.on("pageerror", lambda e: errors.append(str(e)))
        p.goto(preview_server+"/")
        assert not p.get_by_text("Подходят для отклика").count()
        assert not p.locator('aside a[href="/recommendations"]').count()
        assert p.locator(".days rect").count() == 7
        p.click("#hh-control [value=search]")
        p.wait_for_selector("#hh-control [value=stop_run]")
        with engine.begin() as conn:
            run = one(conn, "SELECT id FROM search_runs WHERE status='QUEUED' AND adapter='hh_browser_search'")
            options = preferences(conn, "hh_browser_options", {})
            query(conn, """UPDATE search_runs SET browser_cursor=CAST(:cursor AS jsonb),
                  counters=CAST(:counts AS jsonb) WHERE id=:id""", id=run["id"],
                  cursor=encode({"plan":[{}, {"phrase":"Product Manager","remote":True}],
                                 "index":1,"url":"https://hh.ru/search/vacancy?page=3"}),
                  counts=encode({"found":10,"new":4,"skipped":6,"finished_queries":1}))
        p.get_by_text("«Product Manager» · Удалённо · Страница 4").wait_for()
        assert p.locator("[data-activity=percent]").inner_text()=="50%"
        assert p.locator("[data-activity=known]").inner_text()=="6"
        p.click("#hh-control [value=stop_run]")
        p.get_by_text("Остановлен",exact=True).wait_for()
        assert p.url == preview_server+"/"
        with engine.connect() as conn:
            assert preferences(conn, "hh_browser_options", {}) == options
        assert not errors
        browser.close()


def test_workspace_navigation_and_filter_reset(db_client, preview_server):
    with sync_playwright() as w:
        browser = w.chromium.launch()
        p = browser.new_page(viewport={"width":1280,"height":720})
        p.set_default_timeout(4500)
        errors = []
        p.on("pageerror", lambda e: errors.append(str(e)))
        p.goto(preview_server+"/vacancies?q="+uuid4().hex)
        p.fill("#search [name=q]", "")
        p.press("#search [name=q]", "Enter")
        p.wait_for_url(preview_server+"/vacancies")
        p.click("#rail")
        p.click("#theme")
        for path in ["/", "/settings", "/board", "/archive?page=1", "/resumes", "/analytics"]:
            assert p.goto(preview_server+path).ok
            assert p.locator("html").get_attribute("data-theme") == "dark"
            assert p.locator("html").get_attribute("data-rail") == "mini"
            assert p.locator("main").evaluate("e=>e.scrollWidth<=e.clientWidth")
        assert not errors
        browser.close()
