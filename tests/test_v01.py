import os
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.config import engine
from app.db import query
from app.main import app
from app.sources import ManualSource, canonical


@pytest.mark.parametrize("value", [
    "javascript:alert(1)", "https://hh.ru.evil.example/vacancy/1",
    "https://evil@hh.ru/vacancy/1", "https://hh.ru:444/vacancy/1",
    "http://hh.ru/vacancy/1", "https://hh.ru/vacancy/1/details",
])
def test_unsafe_link(value):
    assert canonical(value) is None


def test_regional_hh_link_and_markdown():
    link = "https://nahabino.hh.ru/vacancy/140459664"
    expected = [{"external_id": "140459664", "canonical_url": "https://hh.ru/vacancy/140459664"}]
    assert ManualSource.parse(link + "?query=sql&hhtmFrom=vacancy_search_list")[0] == expected
    assert ManualSource.parse(f"[Вакансия]({link})")[0] == expected


def test_search_link_requires_individual_vacancy():
    from app.sources import is_search_link
    cards, pending = ManualSource.parse("https://hh.ru/search/vacancy?text=SQL")
    assert cards == []
    assert len(pending) == 1 and is_search_link(pending[0])


@pytest.fixture
def db_client():
    if os.getenv("JOBSCOUT_TEST_DB") != "1":
        pytest.skip("Requires a disposable migrated PostgreSQL database.")
    with TestClient(app) as client:
        yield client


def test_import_ui(db_client):
    cs = db_client
    assert cs.get("/health").json()["database"] == "ok"
    assert cs.get("/import").status_code == 200
    assert cs.post("/import", data={"action": "import"}).status_code == 403
    token = cs.cookies["scout_csrf"]
    external_id = str(uuid4().int % 10**20)
    raw = f"url,title\nhttps://hh.ru/vacancy/{external_id},Test\n".encode()
    for _ in range(2):
        result = cs.post("/import", data={"csrf": token, "profile": ["1","2"]},
                         files={"files": ("synthetic.csv", raw)})
        assert result.status_code == 200
    with engine.connect() as conn:
        first = query(conn, "SELECT id,first_seen_at,last_seen_at,availability_status FROM vacancies WHERE external_id=:external", external=external_id).one()
        assert first.availability_status == "UNKNOWN"
        assert query(conn, "SELECT count(*) FROM vacancy_profiles WHERE vacancy_id=:id", id=first.id).scalar() == 2
        assert query(conn, "SELECT count(*) FROM vacancy_observations WHERE vacancy_id=:id", id=first.id).scalar() == 1
    assert cs.get(f"/vacancies/{first.id}").status_code == 200
    assert cs.post(f"/vacancies/{first.id}", data={"csrf": token, "description": "Полное описание"}).status_code == 200
    imported = cs.post("/import", data={"csrf": token, "input": f"https://hh.ru/vacancy/{external_id}"})
    assert imported.status_code == 200
    assert f'href="/vacancies/{first.id}"' in imported.text
    with engine.connect() as conn:
        assert query(conn, "SELECT description FROM vacancies WHERE id=:id", id=first.id).scalar() == "Полное описание"
    assert cs.get("/").status_code == 200
    assert cs.get("/settings").status_code == 200
    assert cs.get("/profiles").status_code == 200
    assert cs.get("/vacancies").status_code == 200


def test_import_copied_vacancy(db_client):
    client = db_client
    client.get("/import")
    token = client.cookies["scout_csrf"]
    vacancy_id = str(uuid4().int % 10**20)
    response = client.post("/import", data={
        "csrf": token, "format": "vacancy", "vacancy_url": f"https://hh.ru/vacancy/{vacancy_id}",
        "input": "Инженер данных\nКомпания: Пример\nот 100 000 ₽ на руки\nГород: Москва\nОбязанности\nРазрабатывать ETL.",
    })
    assert response.status_code == 200
    with engine.connect() as conn:
        card = query(conn, """
            SELECT title,employer_name,salary_from,area,description,completeness
            FROM vacancies WHERE external_id=:id
            """, id=vacancy_id).one()
        assert tuple(card) == ("Инженер данных", "Пример", 100000, "Москва", "Обязанности\nРазрабатывать ETL.", "full")
