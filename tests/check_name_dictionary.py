"""Fixtures and persisted dictionary checks for check_name_dictionary_browser.mjs."""
import asyncio
import io
import json
import sys

from openpyxl import load_workbook
from sqlalchemy import select
from starlette.requests import Request

from app.config import settings
from app.models import Dictionary, Entity, EntityAlias, SentenceRow, TextDoc
from app.services import guests
from app.web.export import export_entity_mentions

HERO = "Андрей Болконский"
ALIAS = "Болконский"


def seed(db):
    if db.scalar(select(TextDoc.id).limit(1)) is not None:
        raise RuntimeError("Expected empty workspace")
    names = [(f"Имя{i}", "PER") for i in range(305)]
    names.extend([("ИмяГорода", "LOC"), (HERO, "PER"), (ALIAS, "PER")])
    doc = TextDoc(title="Указатель", raw_text=". ".join(n for n, _ in names), status="ready")
    db.add(doc)
    db.flush()
    db.add(EntityAlias(norm=ALIAS, canonical=HERO))
    for idx, (name, kind) in enumerate(names):
        row = SentenceRow(text_id=doc.id, idx=idx, paragraph_idx=1, text=name, n_words=len(name.split()),
                          tree_depth=1, n_clauses=1, sent_type="simple")
        db.add(row)
        db.flush()
        db.add(Entity(text_id=doc.id, sentence_id=row.id, etype=kind, surface=name, norm=name,
                      start_char=0, end_char=len(name)))
    shared = "Имя0 и Имя1, Имя0."
    row = SentenceRow(text_id=doc.id, idx=len(names), paragraph_idx=1, text=shared, n_words=4,
                      tree_depth=1, n_clauses=1, sent_type="simple")
    db.add(row)
    db.flush()
    for start in (0, 7, 13):
        name = shared[start:start + 4]
        db.add(Entity(text_id=doc.id, sentence_id=row.id, etype="PER", surface=name, norm=name,
                      start_char=start, end_char=start + 4))
    db.commit()


async def check_export(db):
    req = Request({"type": "http", "query_string": b"offset=100"})
    response = export_entity_mentions(req, [f"Имя{i}" for i in range(305)] + [HERO], db)
    content = b"".join([part async for part in response.body_iterator])
    workbook = load_workbook(io.BytesIO(content))
    rows = list(workbook["Предложения"].values)[1:]
    assert len(rows) == 308
    assert rows[-1][2:] == ("Имя0 и Имя1, Имя0.", "Имя0, Имя1", 3)
    assert rows[-2][2:] == (ALIAS, HERO, 1)
    assert all(r[2] != "ИмяГорода" for r in rows)


def verify(db, excluded):
    results = {d.name: {e.surface: e for e in d.entries} for d in db.scalars(select(Dictionary))}
    assert set(results["etype"]) == {f"Имя{i}" for i in range(305)} - {excluded}
    assert {e.category for e in results["etype"].values()} == {"персона"}
    for mode, category in [("person", HERO), ("none", None)]:
        entries = results[mode]
        assert set(entries) == {HERO, ALIAS}
        assert {e.category for e in entries.values()} == {category}
        assert entries[HERO].phrase and not entries[ALIAS].phrase


if __name__ == "__main__":
    if "@guest-db:5432/guest_temp" not in settings.guest_database_url or "@db:5432/guest_preview" not in settings.sqlalchemy_url:
        raise RuntimeError("Expected isolated guest preview")
    args = json.load(sys.stdin)
    with guests.access(args["sid"]) as (session, _):
        if "excluded" in args:
            verify(session, args["excluded"])
        else:
            seed(session)
            asyncio.run(check_export(session))
