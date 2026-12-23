from uuid import uuid4

from app.config import engine, settings
from app.db import one, query
from app.matching import WEIGHTS, candidate, model_input, score, sections
from app.talent import ALGORITHM, VacancyAssessment, resume_match_facts, preferences
from test_v01 import db_client


def resume():
    return resume_match_facts({"facts":{}, "source_text":
        "Data Engineer\nСпециализации: Дата-сайентист\nОпыт работы: 5 лет 5 месяцев\n"
        "Июн 2026 –\nДек 2026\n7 мес\nData Engineer\nSQL и Airflow\nДостижения:\nУскорил загрузку\n"
        "Авг 2025 –\nМай 2026\n10 мес\nИнженер данных\n" + "Витрины данных\n"*40 +
        "Достижения:\nОптимизировал ETL\nАвг 2021 –\nИюл 2025\n4 года\nПродакт-менеджер\n"
        "Поставщики, ассортимент, закупки\nНавыки\nSQL\nPostgreSQL\nКонтакты\ntest@example.org"})


def test_all_jobs_and_tenure():
    f = resume()
    assert f["roles"] == ["Data Engineer"]
    assert [n for n,_,_ in candidate(f)["jobs"]] == [7,10,48]
    card = dict(title="Инженер данных", experience="3–6 лет", description="Обязанности\nSQL")
    assert score(card,f,WEIGHTS,1)["breakdown"]["experience"] == 17/36
    assert score(dict(card,title="Product Manager"),f,WEIGHTS,2)["breakdown"]["experience"] == 1
    payload = model_input(card,f)
    assert "ассортимент" in payload["resume"]["experience"][-1]["evidence"]
    assert "test@example.org" not in str(payload)


def test_optional_and_constraints():
    card = dict(title="Data Engineer", description="Требования:\nОбязательно SQL и Kafka\nБудет плюсом:\nPython\nУсловия:\nExcel",
                skills=["SQL","Python"], completeness="full")
    job = sections(card)
    assert job["optional"] == ["python"]
    assert "Python" not in job["skills"] and "excel" not in job["skills"]
    f = resume()
    base = score(card,f,WEIGHTS,1)
    assert base["score"] <= 59 and "kafka" in base["gaps"]
    assert score(dict(card,salary_to=100,work_format="офис",currency="RUB"),f,WEIGHTS,1)==base
    assert score(card,f,WEIGHTS,1,dict(duties=4,skills=4,industry=4,bonus=4))["score"] <= 59
    assert score(card,f,WEIGHTS,1,dict(duties=-1,skills=-1))==base


def test_snapshot_once_even_for_archived(db_client, monkeypatch):
    from app import rescore, work
    from app.talent import LLMProvider, set_preference
    monkeypatch.setattr(settings, "ollama_model", "test-model")
    monkeypatch.setattr(LLMProvider, "analyze", lambda *args: VacancyAssessment(
        duties=4,skills=3,industry=-1,bonus=-1))
    with engine.connect() as conn:
        # Roll back the whole fixture, including snapshot state.
        query(conn, "UPDATE resumes SET archived_at=now()")
        query(conn, "UPDATE vacancies SET description=NULL,snippet=NULL")
        uid = str(uuid4().int % 10**17)
        r = one(conn, "INSERT INTO resumes(name,profile_id) VALUES (:name,1) RETURNING id",name=uid)
        query(conn, """INSERT INTO resume_versions(resume_id,source_text,facts,fingerprint)
            VALUES (:id,'Навыки: SQL','{}',:uid)""",id=r["id"],uid=uid)
        card = one(conn, """INSERT INTO vacancies(external_id,canonical_url,title,description,availability_status)
            VALUES (:uid,:url,'Data Engineer',:body,'ARCHIVED') RETURNING id""",
            uid=uid,url="https://hh.ru/vacancy/"+uid,body="Подготовка и расчёт отчётов по продажам с SQL.")
        set_preference(conn,"hh_browser_options",{"auto_analysis":True})
        assert rescore.prepare(conn)["total"]==1
        assert work.tick_auto_match(conn)
        assert rescore.prepare(conn)["index"]==1
        assert not preferences(conn,rescore.SWEEP,{}).get("ids")
        assert not work.tick_auto_match(conn)
        assert one(conn,"SELECT availability_status FROM vacancies WHERE id=:id",id=card["id"])["availability_status"]=="ARCHIVED"
        assert one(conn,"SELECT count(*) AS n FROM vacancy_matches WHERE vacancy_id=:id AND algorithm_version=:v",
                   id=card["id"],v=ALGORITHM)["n"]==2
