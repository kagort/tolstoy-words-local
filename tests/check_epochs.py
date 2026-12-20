"""Run in qvgeocheck-web-1 with PYTHONPATH=/app python tests/check_epochs.py.

Only creates tables in new schemas inside an outer transaction rolled back on exit.
"""
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.requests import Request

from app.db import Base, engine
from app.models import Corpus, TextDoc
from app.services.selection import from_params
from app.web.epochs import YEARS, context, nearest, update


def check(db):
    docs = [TextDoc(title=name, raw_text=name, status="ready") for name in ["A", "B"]]
    db.add(Corpus(name="Corpus", texts=docs))
    db.commit()

    def pin(scope, year, query="corpus_id=1&texts=1"):
        req = Request({"type": "http", "query_string": query.encode()})
        return update(req, scope, year, db)["pins"]

    def read(ids):
        sel = from_params(db, {"corpus_id": "1", "texts": ids})
        return context(db, sel)["pins"]

    assert not read(["1"])["text"]["year"]
    assert not read([])["corpus"]["year"]
    pin("corpus", 1815)
    pin("text", 1000)
    assert read(["1"])["text"]["year"] == 1000
    assert read(["2"])["text"]["year"] is None
    assert read(["2"])["corpus"]["year"] == 1815
    assert list(read(["1", "2"])) == ["corpus"]
    assert not context(db, from_params(db, {"texts": ["1", "2"]}))["pins"]
    assert pin("text", 1812)["text"]["layer"] == 1815
    assert pin("text", 1)["text"]["layer"] == -1
    pin("text", None)
    assert read(["1"])["text"]["year"] is None
    assert read(["1"])["corpus"]["year"] == 1815
    for year in (0, -2001, 2027):
        try:
            pin("text", year)
        except HTTPException as exc:
            assert exc.status_code == 422
        else:
            raise AssertionError(year)
    pin("text", -500)


if __name__ == "__main__":
    for year in YEARS[:-1]:
        suffix = str(year).replace("-", "bc")
        assert Path(f"app/static/history/world_{suffix}.geojson").is_file()
    assert nearest(1812) == 1815 and nearest(1) == -1
    with engine.connect() as conn:
        tx = conn.begin()
        try:
            for _ in range(2):
                schema = "epoch_test_" + uuid4().hex
                conn.execute(text("CREATE SCHEMA " + schema))
                conn.execute(text("SET LOCAL search_path TO " + schema))
                Base.metadata.create_all(conn, checkfirst=False)
                with Session(conn, join_transaction_mode="create_savepoint") as session:
                    check(session)
        finally:
            tx.rollback()
    print("Epoch pins OK")
