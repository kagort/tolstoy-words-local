"""8.2. Run in a disposable Compose project with compose.guest-test.yml after alembic upgrade head."""
import json
import subprocess
import sys
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from sqlalchemy import select, text

from app.db import SessionLocal, engine
from app.models import (Corpus, CustomMap, Dictionary, Entity, ManualRule,
                        Job, MentionSplit, Place, SentenceRow, TextDoc)
from app.services import accounts, custom_maps, entities, geo, ingest, jobs, manual_rules, mention_splits, textdelete

PASSWORD = "test-only-82-pass"
BODY = "Пьер приехал в Москву. Безухов ждал дома. Иван вошёл в комнату. Иван вошёл в комнату. "
POINT = dict(id="p", name="Петровка", entity=None, variants=[], x=0.5, y=0.5)


def upload(db, cid=None):
    data = BODY + ("Петровка — улица в Москве." if cid != 2 else "Петровка — деревня в России.")
    return ingest.create_text(db, filename="case.txt", data=data.encode(), corpus_ids=[cid] if cid else []).id


def drain():
    jobs.run_pending()
    with SessionLocal() as db:
        errors = list(db.execute(select(Job.status, Job.error).where(Job.status != "done")))
        assert not errors, errors


def seed():
    with SessionLocal.begin() as db:
        for cid in (1, 2):
            db.add(Corpus(name=f"Корпус {cid}"))
            db.flush()
            tid = upload(db, cid)
            assert tid == cid
    drain()
    with SessionLocal.begin() as db:
        names = list(db.scalars(select(Entity.norm).where(Entity.text_id == 1).order_by(Entity.id)))
        print("NER", names)
        assert names.count("Иван") == 2 and {"Пьер", "Безухов"} <= set(names)
        db.add(Dictionary(name="Контроль"))
        db.flush()
        first = db.scalar(select(Entity.id).where(Entity.text_id == 1, Entity.norm == "Иван").order_by(Entity.id))
        mention_splits.separate(db, [1], "Иван", "Иван", "первый", "PER", [first])
        entities.merge_names(db, ["Безухов"], "Пьер")
        db.flush()
        entities.merge_names(db, ["Пьер"], "Безухов", 1)
        entities.set_hidden(db, ["Москва"], True)
        entities.set_etype(db, ["Петровка"], "LOC")
        entities.set_etype(db, ["Россия"], "ORG")
        geo.set_place(db, "Петровка", "coords", "55.75, 37.62")
        data = Path("docs/Screenshots/test_map.jpg").read_bytes()
        db.add(CustomMap(id="map", title="Пример", image=data, mime="image/jpeg", points=[POINT]))
        db.flush()
        if manual_rules.personal(db):
            manual_rules.save(db, "all", "image", {"map": {}}, map_id="map")
            for scope in ("1", "corpus:1"):
                manual_rules.save(db, scope, "map", {"": {"map_id": "map"}}, map_id="map")
                manual_rules.save(db, scope, "epoch", {"": {"year": 1812, "layer": 1815}})
        else:
            from app.models import EpochPin, MapPin
            for binding in (dict(text_id=1), dict(corpus_id=1)):
                db.add_all([MapPin(map_id="map", **binding), EpochPin(year=1812, layer=1815, **binding)])


def snapshot():
    with SessionLocal() as db:
        sentences = dict(db.execute(select(SentenceRow.id, SentenceRow.text)).all())
        rows = sorted((tid, idx, sentences[sid], name, kind, start, end)
                      for sid, tid, _, idx, name, kind, start, end in entities._canonical_rows(db, [1, 2]))
        counts = []
        for tid, target in [(1, "Безухов"), (2, "Пьер")]:
            index = entities.entity_index(db, [tid])["items"]
            freq = {i["name"]: i["count"] for i in index}
            print(tid, freq)
            assert freq.get(target) == 2 and "Москва" not in freq
            if tid == 2:
                assert next(i["etype"] for i in index if i["name"] == "Россия") == "ORG"
            point = next(p for p in geo.place_map(db, [tid])["points"] if p["name"] == "Петровка")
            assert (point["lat"], point["lon"], point["count"]) == (55.75, 37.62, 1)
            counts.append(freq)
        chart = db.get(CustomMap, "map")
        assert chart.image == Path("docs/Screenshots/test_map.jpg").read_bytes()
        hits = custom_maps.occurrences(db, [1, 2], chart.points)
        assert sum(map(len, hits["p"].values())) == 2
        assert db.scalar(select(MentionSplit.entity_id)) is not None
        rules = {}
        for model in (ManualRule, CustomMap, MentionSplit):
            table = model.__tablename__
            rules[table] = db.scalars(text(
                f"SELECT to_jsonb(t) - 'entity_id' - 'image' FROM {table} t ORDER BY 1")).all()
        return json.dumps([rows, counts, rules], sort_keys=True)


def check_reconnect():
    with SessionLocal.begin() as db:
        row = db.scalar(select(MentionSplit))
        row.end_char += 1
    entities.run_ner(None, 1)
    with SessionLocal.begin() as db:
        row = db.scalar(select(MentionSplit))
        assert row.entity_id is None
        assert not mention_splits.groups(db, [1])[0]["pending"][0]["choices"]
        row.end_char -= 1
        row.sentence_idx = 999
    entities.run_ner(None, 1)
    with SessionLocal.begin() as db:
        pending = mention_splits.groups(db, [1])[0]["pending"][0]
        assert len(pending["choices"]) == 2
        target = pending["choices"][0][0]
        mention_splits.reconnect(db, [1], pending["id"], target)
        assert db.get(MentionSplit, pending["id"]).entity_id == target
    print("changed span, duplicate and manual reconnect OK")


def check_scope():
    from app.services.selection import from_params
    from app.services.custom_maps import pins
    from app.web.epochs import context

    with SessionLocal() as db:
        other = db.get(Corpus, 2)
        other.texts.append(db.get(TextDoc, 1))
        db.flush()
        geo.set_place(db, "Петровка", "coords", "51, 39", scope="corpus:1")
        geo.set_place(db, "Петровка", "coords", "52, 40", scope="corpus:2")
        entities.set_hidden(db, ["Иван"], True, scope="corpus:2")
        entities.set_etype(db, ["Безухов"], "ORG", scope="corpus:1")
        def latitude():
            return next(p["lat"] for p in geo.place_map(db, [1])["points"] if p["name"] == "Петровка")
        for cid, lat in [(1, 51), (2, 52), (None, 55.75)]:
            sel = from_params(db, {"corpus_id": cid, "texts": [1]})
            assert latitude() == lat
            assert pins(db, sel)["text"] == "map"
            assert context(db, sel)["pins"]["text"]["year"] == 1812
            names = {i["name"]: i["etype"] for i in entities.entity_index(db, [1])["items"]}
            assert ("Иван" not in names) == (cid == 2)
            assert names["Безухов"] == ("ORG" if cid == 1 else "PER")
        geo.set_place(db, "Петровка", "coords", "53, 41", scope="1")
        from_params(db, {"corpus_id": 2})
        assert latitude() == 53
        points = geo.place_map(db, [1, 2])["points"]
        assert sorted((r["lat"], r["count"]) for r in points if r["name"] == "Петровка") == [(52, 1), (53, 1)]
        geo.set_place(db, "Петровка", "reset", scope="1")
        assert latitude() == 52
        entities.split_name(db, "Пьер", scope="1")
        assert (1, "Пьер") not in entities.overrides(db)["text"]
        db.delete(db.get(Corpus, 1))
        db.flush()
        assert db.get(TextDoc, 1) and db.scalar(select(MentionSplit))
        assert not db.scalar(select(ManualRule).where(ManualRule.corpus_id == 1))
        assert db.scalar(select(ManualRule).where(ManualRule.scope == "text"))
    print("text > corpus > all, independent maps and reset OK")


def check_reset():
    with SessionLocal.begin() as db:
        db.delete(db.get(Corpus, 1))
    textdelete.delete_text_now(1)
    with SessionLocal.begin() as db:
        assert not db.scalar(select(MentionSplit))
        assert not db.scalar(select(ManualRule).where(ManualRule.text_id == 1))
        assert db.get(CustomMap, "map")
        tid = upload(db)
        assert tid != 1
    drain()
    with SessionLocal() as db:
        freq = {i["name"]: i["count"] for i in entities.entity_index(db, [tid])["items"]}
        assert freq["Пьер"] == freq["Безухов"] == 1 and freq["Иван"] == 2 and "Москва" in freq
        assert not db.scalar(select(ManualRule).where(ManualRule.text_id == tid))
    print("delete and reupload without inherited corrections OK")


def check_retention():
    with SessionLocal.begin() as db:
        now = db.scalar(text("SELECT now()"))
        start = now - timedelta(hours=71)
        db.get(TextDoc, 1).created_at = start
        corpus = db.get(Corpus, 1)
        corpus.created_at = start
        newer = db.get(TextDoc, 2)
        newer.created_at = start + timedelta(hours=1)
        corpus.texts.append(newer)
        db.flush()
        geo.set_place(db, "Петровка", "coords", "50, 39", scope="corpus:1")
        manual_rules.save(db, "corpus:1", "epoch", {"": {"year": 1910, "layer": 1}})
    deadline = start + timedelta(hours=72)
    with SessionLocal() as db:
        accounts.purge(db, deadline - timedelta(microseconds=1))
        assert db.get(TextDoc, 1) and db.scalar(select(MentionSplit))
        assert db.scalar(select(ManualRule).where(ManualRule.text_id == 1))
        accounts.purge(db, deadline)
        assert not db.get(TextDoc, 1) and db.get(TextDoc, 2) and db.get(Corpus, 1)
        assert not db.scalar(select(MentionSplit))
        assert not db.scalar(select(ManualRule).where(ManualRule.text_id == 1))
        db.info["corpus_id"] = 1
        assert manual_rules.effective(db, "place")[2, "петровка"]["lat"] == 50
        assert manual_rules.effective(db, "epoch")[2, ""]["year"] == 1910
        assert db.get(CustomMap, "map")
        accounts.purge(db, deadline + timedelta(hours=1))
        for model in (TextDoc, ManualRule, CustomMap):
            assert db.scalar(select(model)) is None
        assert db.get(Corpus, 1) is None
    print("72 hours per upload, no orphan rules or maps OK")


def main():
    if not __debug__ or (engine.url.host, engine.url.database, engine.url.username) != ("db", "guest_preview", "guest_preview"):
        raise RuntimeError("Use the disposable guest preview database only")
    if sys.argv[1:] == ["preview"]:
        import uvicorn
        if not accounts.authenticate("preview82", PASSWORD):
            with accounts.database(accounts.create("preview82", PASSWORD)):
                seed()
        uvicorn.run("app.main:app", host="0.0.0.0", port=8000)
        return
    if len(sys.argv) == 1:
        with TemporaryDirectory() as tmp:
            user = "check82_" + uuid4().hex
            for phase in ("seed", "verify"):
                subprocess.run([sys.executable, __file__, phase, user, tmp], check=True)
        return
    phase, user, tmp = sys.argv[1:]
    path = Path(tmp) / "snapshot"
    if phase == "seed":
        accounts.create(user, PASSWORD)
    with accounts.database(accounts.authenticate(user, PASSWORD)[0]):
        if phase == "seed":
            seed()
            path.write_text(snapshot())
            return
        expected = path.read_text()
        assert snapshot() == expected
        for run in (entities.run_ner, ingest.run_ingest):
            for tid in (1, 2):
                run(None, tid)
            drain()
            assert snapshot() == expected, run.__name__
        print("restart, NER, ingest OK")
        check_reconnect()
        check_scope()
        check_reset()
    second = accounts.create(user + "_2", PASSWORD)
    with SessionLocal() as db:
        admin_before = db.execute(select(TextDoc.id).order_by(TextDoc.id)).all()
        places_before = db.scalars(select(Place.norm).order_by(Place.norm)).all()
    with accounts.database(second):
        with SessionLocal() as db:
            assert not db.scalar(select(TextDoc)) and not db.scalar(select(ManualRule))
        seed()
        check_retention()
    with accounts.database(accounts.authenticate(user, PASSWORD)[0]), SessionLocal() as db:
        assert db.get(TextDoc, 2) and db.scalar(select(ManualRule))
    with SessionLocal() as db:
        assert db.execute(select(TextDoc.id).order_by(TextDoc.id)).all() == admin_before
        assert db.scalars(select(Place.norm).order_by(Place.norm)).all() == places_before
    print("workspace isolation OK")


if __name__ == "__main__":
    main()
