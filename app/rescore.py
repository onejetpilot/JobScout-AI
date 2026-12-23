"""One-off local upgrade. Run explicitly with python -m app.rescore, never on startup."""
from app.config import engine, settings
from app.db import query, rows
from app.talent import ALGORITHM, WEIGHTS, active_versions, assess, preferences, set_preference

SWEEP = "rescore:" + ALGORITHM


def prepare(conn):
    query(conn, "SELECT pg_advisory_xact_lock(624015559)")
    previous = preferences(conn, SWEEP, None)
    if previous is not None:
        return previous
    versions = active_versions(conn)
    if not versions:
        raise ValueError("Нет действующих резюме")
    weights = preferences(conn, "weights", WEIGHTS)
    cards = rows(conn, """
        SELECT * FROM vacancies
        WHERE length(trim(coalesce(nullif(trim(description),''),snippet,'')))>=40
        ORDER BY compare_selected DESC, (availability_status='ACTIVE') DESC, id DESC
    """)
    for card in cards:
        for version in versions:
            assess(conn, card, version, weights)
    state = {"ids":[v["id"] for v in cards], "versions":[v["id"] for v in versions],
             "model":settings.ollama_model,"total":len(cards)*len(versions),"index":0,"failed":0,"skipped":0}
    set_preference(conn, SWEEP, state)
    return state


if __name__ == "__main__":
    with engine.begin() as connection:
        state = prepare(connection)
        print({k:v for k,v in state.items() if k!="ids"})
