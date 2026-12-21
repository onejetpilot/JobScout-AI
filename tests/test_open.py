from uuid import uuid4

from app.config import engine
from app.db import one, query
from app.importer import ingest
from app.hh_details import parse_page
from test_v01 import db_client


def test_downwards_navigation(db_client):
    from bs4 import BeautifulSoup
    marker = uuid4().hex
    ids = []
    with engine.begin() as c:
        for i in range(32):
            ext = str(uuid4().int % 10**17)
            ids.append(one(c,"""INSERT INTO vacancies(external_id,canonical_url,title,currency,salary_from)
                VALUES(:ext,:url,:title,'RUB',:pay) RETURNING id""",ext=ext,url="https://hh.ru/vacancy/"+ext,
                title=marker if i!=1 else "Other",pay=i+100)["id"])
    def soup(url):
        response = db_client.get(url)
        assert response.status_code == 200
        return BeautifulSoup(response.text,"html.parser")
    base = f"/vacancies?q={marker}&sort=salary"
    page = soup(base)
    url = page.select_one(f"#card-{ids[3]} a")["href"]
    detail = soup(url)
    target = detail.select_one("[data-next-vacancy]")["href"]
    assert target.startswith(f"/vacancies/{ids[2]}?")
    db_client.get("/vacancies?sort=checked")
    form = detail.select_one(".skip-action")
    result = db_client.post(form["action"],data={el["name"]:el["value"] for el in form.select("input")})
    assert BeautifulSoup(result.text,"html.parser").select_one("[data-next-vacancy]")["href"] == target
    last = soup(target).select_one("[data-next-vacancy]")["href"]
    assert last.startswith(f"/vacancies/{ids[0]}?")
    assert not soup(last).select_one("[data-next-vacancy]")
    db_client.get("/vacancies?reset=1")


def test_readable_description():
    from app.description import description_blocks
    text = ("FROG\n— крупный поставщик.\nИщем\nКатегорийного менеджера\n, который знает рынок.\n"
            "Чем предстоит заниматься:\nАнализировать рынок.\nРазвивать продажи.\n"
            "УСЛОВИЯ: • ДМС • Гибрид\nНаш стек:\nPython 3.12 и PostgreSQL 16.")
    assert description_blocks(text) == [
        ("paragraph", "FROG — крупный поставщик."),
        ("paragraph", "Ищем Категорийного менеджера, который знает рынок."),
        ("heading", "Чем предстоит заниматься"),
        ("list", ["Анализировать рынок.", "Развивать продажи."]),
        ("heading", "Условия"), ("list", ["ДМС", "Гибрид"]),
        ("heading", "Наш стек"), ("paragraph", "Python 3.12 и PostgreSQL 16."),
    ]


def test_commute(db_client):
    from app.commute import minutes
    assert minutes("Нахабино") == 15
    assert 35 <= minutes("Тушинская") <= 50
    assert minutes("Планерная") > minutes("Тушинская")
    assert minutes(None) is None and minutes(None,59.9,30.2) is None
    marker = uuid4().hex
    with engine.begin() as c:
        for name in ("Опалиха","Планерная","Без станции"):
            ext = str(uuid4().int % 10**17)
            ingest(c,"manual",ext,[dict(external_id=ext,canonical_url="https://hh.ru/vacancy/"+ext,
                   title=marker,work_address="Москва, "+name)],[])
    url = f"/vacancies?q={marker}&sort=commute"
    page = db_client.get(url).text
    assert page.index("до ст. Опалиха") < page.index("до ст. Планерная") < page.index("Без станции")
    assert db_client.get(url+"&commute=45").text.count('id="card-') == 1
    db_client.get("/vacancies?reset=1")


def test_distances(db_client):
    import re
    from app.distance import estimate
    assert estimate("Москва") == (None, None)
    assert estimate("Санкт-Петербург, Пушкинская, улица Ленина, 1") == (None, None)
    assert estimate("Москва, Митино, улица Тестовая, 3")[1] == "Митино"
    marker = uuid4().hex
    ids = []
    for lat in [None, 55.95, 55.86]:
        ext = str(uuid4().int % 10**17)
        url = "https://hh.ru/vacancy/" + ext
        with engine.begin() as c:
            ingest(c,"manual",ext,[dict(external_id=ext,canonical_url=url)],[])
        html = """<script type="application/ld+json">{"@type":"JobPosting","jobLocation":{
            "geo":{"latitude":LAT,"longitude":37.1917}}}</script>
            <h1 data-qa="vacancy-title">MARKER</h1>
            <div data-qa="vacancy-view-raw-address">Москва, улица Тестовая, 3</div>
            <div data-qa="vacancy-description">Разработка систем обработки и хранения данных на PostgreSQL.</div>"""
        data = dict(url=url,state="ACTIVE",html=html.replace("LAT",str(lat or "null")).replace("MARKER",marker),
                    **db_client.get("/api/open-card").json())
        saved = db_client.post("/api/open-card",data=data).json()
        ids.append(saved["id"])
        assert bool(saved["distance_km"] is not None) == bool(lat)
    page = db_client.get(f"/vacancies?q={marker}&sort=commute&radius=5").text
    assert 'name="radius"' not in page and 'name="commute"' in page
    assert page.count('id="card-') == 3
    db_client.get("/vacancies?reset=1")


def test_opened_card(db_client):
    ext = str(uuid4().int % 10**18)
    url = "https://hh.ru/vacancy/" + ext
    with engine.begin() as conn:
        ingest(conn,"manual",ext,[dict(external_id=ext,canonical_url=url)],[])
    html = """<h1 data-qa="vacancy-title">Data Engineer</h1>
        <div data-qa="vacancy-view-raw-address">Москва, улица Тестовая, 3</div>
        <div><span>Формат работы:</span><span>на месте работодателя или удалённо</span></div>
        <div data-qa="vacancy-description">Разработка систем обработки и хранения данных на PostgreSQL.</div>"""
    assert parse_page(html,ext)["work_format"] == "На месте работодателя или удалённо"
    data = dict(url=url,html=html,state="UNKNOWN")
    assert db_client.post("/api/open-card",data=data).status_code == 403
    data.update(db_client.get("/api/open-card").json())
    for _ in range(2):
        res = db_client.post("/api/open-card",data=data)
        assert res.status_code == 200 and res.json()["work_format"] == "На месте работодателя или удалённо"
        assert res.json()["work_address"] == "Москва, улица Тестовая, 3"
    with engine.connect() as c:
        row = one(c,"""SELECT v.description,v.availability_status,f.initial_load FROM vacancies v
            JOIN hh_detail_fetches f ON f.vacancy_id=v.id WHERE v.external_id=:ext""",ext=ext)
        assert not row["initial_load"] and row["availability_status"] == "ACTIVE" and "PostgreSQL" in row["description"]
    archive = dict(url=url,state="ARCHIVED",archive_marker="vacancy-archived",csrf=data["csrf"])
    restricted = db_client.post("/api/open-card",data=dict(archive,archive_marker="vacancy-restricted")).json()
    assert restricted["availability_status"] == "ARCHIVED"
    marker = f'id="card-{restricted["id"]}"'
    assert marker not in db_client.get("/vacancies?q=PostgreSQL").text
    assert marker in db_client.get("/archive?q=PostgreSQL").text
    for _ in range(2):
        assert db_client.post("/api/open-card",data=archive).json()["availability_status"] == "ARCHIVED"
    with engine.connect() as c:
        saved = one(c,"SELECT description,archived_at,last_checked_at FROM vacancies WHERE external_id=:ext",ext=ext)
        assert saved["description"] == row["description"] and saved["archived_at"] and saved["last_checked_at"]
    assert db_client.post("/api/open-card",data=data).json()["availability_status"] == "ACTIVE"


def test_salary_refresh(db_client):
    ext = str(uuid4().int % 10**18)
    url = "https://hh.ru/vacancy/" + ext
    with engine.begin() as c:
        ingest(c,"manual",ext,[dict(external_id=ext,canonical_url=url)],[])
    html = """<h1 data-qa="vacancy-title">Developer</h1>
              <div data-qa="vacancy-description">Разработка систем обработки и хранения данных на PostgreSQL.</div>"""
    full = '<div data-qa="vacancy-salary">от 100 000 до 150 000 ₽ за месяц, на руки</div>'
    upper = """<script type="application/ld+json">{"@type":"JobPosting","baseSalary":{
             "currency":"RUR","value":{"maxValue":"120000","unitText":"MONTH"}}}</script>"""
    for source, label in [(full,"100 000 – 150 000 ₽ за месяц"),(upper,"до 120 000 ₽ за месяц"),
                          (full,"100 000 – 150 000 ₽ за месяц")]:
        data = dict(url=url,state="ACTIVE",html=html+source,**db_client.get("/api/open-card").json())
        vid = db_client.post("/api/open-card",data=data).json()["id"]
        page = db_client.get(f"/vacancies/{vid}").text
        assert label in page and "Скопировать текст вакансии" in page
        assert "Подготовить письмо" not in page


def test_denied_card(db_client):
    ext = str(uuid4().int % 10**18)
    url = "https://hh.ru/vacancy/" + ext
    with engine.begin() as conn:
        ingest(conn,"manual",ext,[dict(external_id=ext,canonical_url=url)],[])
        vid = one(conn,"SELECT id FROM vacancies WHERE external_id=:ext",ext=ext)["id"]
    assert "data-check-on-open" in db_client.get(f"/vacancies/{vid}").text
    data = dict(url=url,state="UNAVAILABLE",**db_client.get("/api/open-card").json())
    for message in ("Войдите", "HTTP 403", "CAPTCHA"):
        assert db_client.post("/api/open-card",data=dict(data,denial=message)).status_code == 400
    assert "data-check-on-open" in db_client.get(f"/vacancies/{vid}").text
    data["denial"] = "Вам недоступна эта вакансия."
    with engine.begin() as c:
        query(c,"INSERT INTO applications(vacancy_id,notes) VALUES (:id,'test')",id=vid)
        query(c,"INSERT INTO application_events(vacancy_id,details) VALUES (:id,'{}')",id=vid)
        query(c,"""INSERT INTO employer_replies(vacancy_id,kind,subject,fingerprint)
                   VALUES (:id,'message','test',:ext)""",id=vid,ext=ext)
    assert db_client.post("/api/open-card",data=data).json()["deleted"]
    with engine.begin() as c:
        assert not one(c,"SELECT 1 FROM vacancies WHERE id=:id",id=vid)
        assert one(c,"SELECT 1 FROM employer_replies WHERE vacancy_id IS NULL AND fingerprint=:ext",ext=ext)
        new_ext = str(int(ext)+1)
        assert ingest(c,"manual",new_ext,[dict(external_id=new_ext,canonical_url="https://hh.ru/vacancy/"+new_ext)],[])["new"]
    assert f'id="card-{vid}"' not in db_client.get("/vacancies?sort=new").text
    assert f'id="card-{vid}"' not in db_client.get("/archive?sort=new").text


def test_background_denial(db_client):
    from app.hh_worker import save_check
    ext = str(uuid4().int % 10**18)
    with engine.begin() as c:
        ingest(c,"manual",ext,[dict(external_id=ext,canonical_url="https://hh.ru/vacancy/"+ext)],[])
        row = one(c,"SELECT * FROM hh_detail_fetches WHERE external_id=:ext",ext=ext)
    with engine.connect() as c:
        save_check(c,row,status="UNAVAILABLE",error="HTTP 404")
        assert one(c,"SELECT 1 FROM vacancies WHERE external_id=:ext",ext=ext)
        c.commit()
        save_check(c,row,availability="DENIED",details={})
        assert not one(c,"SELECT 1 FROM vacancies WHERE external_id=:ext",ext=ext)


def test_format_filter(db_client):
    import re
    marker = uuid4().hex
    cases = [("На месте работодателя или удалённо",""), ("Гибрид","Удалённая работа"),
             (None,"Формат работы: удаленно"), (None,"Удалённый доступ к серверам"),
             ("Разъездной",""), (None,"3 дня в офисе, 2 дня удаленно")]
    ids = []
    with engine.begin() as c:
        for fmt, text in cases:
            ext = str(uuid4().int % 10**18)
            ingest(c,"manual",ext,[dict(external_id=ext,canonical_url="https://hh.ru/vacancy/"+ext,
                title=marker,work_format=fmt,description=text or "test")],[])
            ids.append(one(c,"SELECT id FROM vacancies WHERE external_id=:ext",ext=ext)["id"])
    for key, expected in [("remote",[0,2]), ("office",[0]), ("hybrid",[1,5]), ("travel",[4]), ("unknown",[3])]:
        res = db_client.get(f"/vacancies?q={marker}&work_format={key}&sort=score_desc")
        assert res.status_code == 200
        assert sorted(map(int,re.findall(r'<tr id="card-(\d+)"',res.text))) == [ids[i] for i in expected]
    assert 'value="unknown" selected' in db_client.get("/vacancies").text
    db_client.get("/vacancies?reset=1")


def test_structured_address():
    html = """<script type="application/ld+json">{"@type":"JobPosting","title":"Test",
        "jobLocation":{"address":{"addressLocality":"Москва","streetAddress":"Улица Тестовая, 7"}},
        "description":"Разработка систем обработки и хранения данных на PostgreSQL."}</script>"""
    assert parse_page(html,"5")["work_address"] == "Москва, Улица Тестовая, 7"
    assert "work_address" not in parse_page(html.replace("Улица Тестовая, 7",""),"5")
