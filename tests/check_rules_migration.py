"""Run at revision 0019 in a fresh, disposable Compose database only."""
from uuid import uuid4
from alembic import command
from alembic.config import Config
from sqlalchemy import text, select

from app.db import Base, engine, SessionLocal
from app.models import ManualRule, EntityAlias, EntityOverride, Place, TextDoc, Corpus, EpochPin, CustomMap, MapPin
from app.services import accounts, manual_rules

if (engine.url.host, engine.url.database, engine.url.username) != ("db", "guest_preview", "guest_preview"):
    raise RuntimeError("Expected isolated guest preview")
uid = uuid4().hex
with engine.begin() as conn:
    assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "0019"
    schema = accounts._schema(uid)
    conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    conn.execute(text("SELECT set_config('search_path', :schema, true)"), {"schema": schema})
    Base.metadata.create_all(conn, tables=[t for t in Base.metadata.sorted_tables if t is not ManualRule.__table__])
    conn.execute(text("ALTER TABLE entity_overrides ADD COLUMN created_at timestamptz NOT NULL DEFAULT now()"))
with accounts.database(uid), SessionLocal.begin() as db:
    doc = TextDoc(title="A", raw_text="A")
    db.add_all([Corpus(name="C", texts=[doc]), TextDoc(title="B", raw_text="B"),
                EntityOverride(norm="A", etype="LOC"), Place(norm="x", lat=1, lon=2, source="manual"),
                CustomMap(id="m", title="M", mime="image/jpeg", image=b"jpg")])
    db.flush()
    db.add_all([EntityAlias(norm="A", canonical="B"), EntityAlias(norm="A", canonical="C", text_id=doc.id),
                EpochPin(year=1800, layer=1, corpus_id=1), MapPin(text_id=doc.id, map_id="m")])
    tid = doc.id
command.upgrade(Config("alembic.ini"), "head")
with accounts.database(uid), SessionLocal() as db:
    db.info["corpus_id"] = 1
    names = manual_rules.effective(db, "name")
    assert names[tid, "A"]["canonical"] == "C" and names[tid, "A"]["etype"] == "LOC"
    assert len(names) == len(manual_rules.effective(db, "place")) == 2
    assert manual_rules.effective(db, "epoch")[tid, ""]["year"] == 1800
    assert manual_rules.effective(db, "map")[tid, ""]["map_id"] == "m"
    assert not db.scalar(select(EntityOverride)) and not db.scalar(select(Place))
print("0019 -> 0020 OK")
