"""8.5. Run in an isolated qv85check Compose project with an empty migrated database."""
import json
from io import BytesIO
from uuid import uuid4
from zipfile import ZipFile

from sqlalchemy import select, func

from app.db import engine, SessionLocal
from app.models import Corpus, CustomMap, Entity, ManualRule, MentionSplit, TextDoc
from app.services import accounts, archive_review, entities, geo, ingest, manual_rules, settings_archive
from app.services.archive_import import Plan, Selection
from check_settings_persistence import PASSWORD, seed, upload, drain

if not __debug__ or (engine.url.host, engine.url.database, engine.url.username) != ("db", "guest_preview", "guest_preview"):
    raise RuntimeError("Isolated database required")


def account():
    return accounts.database(accounts.create("archive_" + uuid4().hex, PASSWORD))


def make_target():
    with SessionLocal.begin() as db:
        db.add_all([Corpus(id=7, name="Корпус 1"), Corpus(id=8, name="Корпус 2")])
        db.flush()
        db.add(TextDoc(title="Посторонний", raw_text="Третий", status="ready"))
        db.flush()
        first = upload(db, 7)
        second = upload(db, 8)
        db.get(TextDoc, second).raw_text = db.get(TextDoc, second).raw_text.replace(
            "Петровка — улица в Москве.", "Петровка — деревня в России.")
        db.get(TextDoc, second).norm_text = db.get(TextDoc, second).raw_text
    drain()
    return first, second


def apply(db, pkg, sel):
    plan = Plan(db, pkg, sel)
    return Plan(db, pkg, sel, commit=True).apply(plan.token)


def reject(fn):
    try:
        fn()
    except ValueError:
        return
    raise AssertionError("Expected a rejected import")


def run():
    with account():
        seed()
        with SessionLocal.begin() as db:
            geo.set_place(db, "Москва", "coords", "55, 38", scope="corpus:1")
            with settings_archive.export(db, "all", []) as out:
                raw = out.read()
    pkg = archive_review.read(BytesIO(raw), full=True)
    with account():
        first, second = make_target()
        data = dict(texts={"t1": first, "t2": second}, corpora={"c1": 7, "c2": 8},
                    sections=["name", "place", "epoch", "map", "mention"])
        sel = Selection.model_validate_json(json.dumps(data))
        with SessionLocal.begin() as db:
            assert not Plan(db, pkg, sel).changed
            assert not Plan(db, pkg, sel).issues
            assert not db.scalar(select(ManualRule))
            assert apply(db, pkg, sel) > 0
        with SessionLocal.begin() as db:
            assert apply(db, pkg, sel) == 0
            assert db.scalar(select(func.count()).select_from(CustomMap)) == 1
            assert db.scalar(select(func.count()).select_from(MentionSplit)) == 1
            assert not db.scalar(select(ManualRule).where(ManualRule.text_id == 1))
            assert db.scalar(select(ManualRule).where(ManualRule.corpus_id == 7, ManualRule.kind == "place"))
            assert db.scalar(select(ManualRule).where(ManualRule.kind == "map")).map_id == db.scalar(select(CustomMap.id))
            assert manual_rules.effective(db, "epoch")[first, ""]["year"] == 1812
            counts = {e["name"]: e["count"] for e in entities.entity_index(db, [first])["items"]}
            assert counts["Безухов"] == 2 and counts["Иван (первый)"] == 1
            geo.set_place(db, "Петровка", "coords", "12, 30", scope=str(first))
            geo.set_place(db, "Петровка", "coords", "13, 31")
            stale = Plan(db, pkg, sel)
            assert len(stale.conflicts) == 2
            assert apply(db, pkg, sel) == 0
            sel.mode, sel.replace = "manual", {0}
            assert apply(db, pkg, sel) == 1
            reject(lambda: Plan(db, pkg, sel, commit=True).apply(stale.token))
            sel.mode = "replace"
            assert apply(db, pkg, sel) == 1
            assert manual_rules.effective(db, "place")[first, "петровка"]["lat"] == 12
            assert manual_rules.effective(db, "place")[second, "петровка"]["lat"] == 55.75
        entities.run_ner(None, first)
        with SessionLocal() as db:
            assert db.scalar(select(MentionSplit.entity_id))
            assert not Plan(db, pkg, sel).conflicts
        print("Rebinding, map, pins, no scope expansion, repeat import, NER, 3 policies and stale preview OK")
    with account():
        first, second = make_target()
        with SessionLocal.begin() as db:
            db.get(TextDoc, first).norm_text += " Новая глава."
        ingest.run_ingest(None, first)
        drain()
        with SessionLocal.begin() as db:
            sel = Selection(texts={"t1": first}, sections={"mention", "place"})
            plan = Plan(db, pkg, sel)
            assert plan.changed == {first}
            ambiguous = next(i for i in plan.issues if "choices" in i)
            assert len(ambiguous["choices"]) == 2
            reject(lambda: apply(db, pkg, sel))
            sel.confirm_changed = True
            assert apply(db, pkg, sel) == 1
            assert not db.scalar(select(MentionSplit))
            chosen = ambiguous["choices"][1]["id"]
            sel.choices = {ambiguous["ref"]: chosen}
            assert apply(db, pkg, sel) == 1
            assert db.scalar(select(MentionSplit.entity_id)) == chosen
            sel.choices = {ambiguous["ref"]: 999999}
            reject(lambda: apply(db, pkg, sel))
            sel.texts = {"t1": first, "t2": first}
            reject(lambda: Plan(db, pkg, sel))
        print("Changed text, explicit confirmation, missing corpus, manual mention, duplicate target OK")
    broken = BytesIO()
    with ZipFile(BytesIO(raw)) as source, ZipFile(broken, "w") as dest:
        for name in source.namelist():
            dest.writestr(name, b"bad image" if name.endswith(".jpg") else source.read(name))
    reject(lambda: archive_review.read(broken, full=True))
    print("Invalid image rejected")


if __name__ == "__main__":
    run()
