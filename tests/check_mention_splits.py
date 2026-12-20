"""Контрольный пример 1.1. Только временная схема qvgeocheck."""
import json
import re
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import func, select
from starlette.requests import Request

from app.config import settings
from app.db import SessionLocal
from app.models import DictionaryEntry, Entity, EntityOverride, Hit, SentenceRow, TextDoc, TokenRow
from app.services import dict_build, entities, geo, guests, matching, mention_splits as splits
from app.web.export import export_entities

NAME = "Олимпия"


def spans(sentence):
    return [SimpleNamespace(type="PER", start=m.start(), stop=m.end()) for m in re.finditer(NAME, sentence)]


def fixture():
    sentences = [f"{NAME} и {NAME}."] + [f"{i}. {NAME}." for i in range(49)]
    with SessionLocal.begin() as db:
        doc = TextDoc(title="Тест", raw_text=" ".join(sentences), status="ready")
        db.add(doc)
        db.flush()
        for i, text in enumerate(sentences):
            row = SentenceRow(text_id=doc.id, idx=i, paragraph_idx=1, text=text, n_words=1,
                              tree_depth=1, n_clauses=1, sent_type="simple")
            db.add(row)
            db.flush()
            for j, span in enumerate(spans(text), 1):
                db.add(TokenRow(sentence_id=row.id, text_id=doc.id, idx=j, form=NAME, form_norm=NAME.lower(),
                                lemma=NAME, lemma_norm=NAME.lower(), upos="PROPN", feats="_", head=0 if j == 1 else 1,
                                deprel="root" if j == 1 else "conj", start_char=span.start, end_char=span.stop))
        return doc.id


def verify(db, tid, expected):
    items = entities.entity_index(db, [tid], features=True)["items"]
    assert {i["name"]: i["count"] for i in items} == expected, items
    assert geo.place_map(db, [tid])["total"] == 1
    assert entities.persons_network(db, [tid])["nodes"][0]["count"] == 35
    assert entities.mentions(db, [tid], NAME)["sentences"][0]["marks"] == [(0, 7)]
    req = Request({"type": "http", "query_string": b""})
    data = json.loads(export_entities("json", req, db).body)
    assert {item["Имя"]: item["Упоминаний"] for item in data["Имена"]} == expected
    return items


def prepare_browser_case(sid):
    """Seed only the fresh guest workspace opened by the Edge check."""
    if "@guest-db:5432/guest_temp" not in settings.guest_database_url or "@db:5432/guest_preview" not in settings.sqlalchemy_url:
        raise RuntimeError("Expected isolated guest preview")
    with guests.lease(sid), guests.database(sid):
        with SessionLocal() as db:
            if db.scalar(select(TextDoc.id).limit(1)) is not None:
                raise RuntimeError("Expected empty workspace")
        tid = fixture()
        tagger = SimpleNamespace(map=lambda texts: [SimpleNamespace(spans=spans(t)) for t in texts])
        with patch.object(entities, "ner_tagger", return_value=tagger), patch.object(entities, "normalize", return_value=NAME):
            entities.run_ner(None, tid)
            with SessionLocal.begin() as db:
                row = db.scalar(select(SentenceRow).where(SentenceRow.idx == 0))
                eid = db.scalar(select(Entity.id).where(Entity.sentence_id == row.id).order_by(Entity.start_char.desc()))
                splits.separate(db, [tid], NAME, NAME, "город", "LOC", [eid])
                row.idx = 56
                db.add(SentenceRow(text_id=tid, idx=57, paragraph_idx=1, text=row.text, n_words=2,
                                   tree_depth=1, n_clauses=1, sent_type="simple"))
            entities.run_ner(None, tid)


def run():
    tid = fixture()
    tagger = SimpleNamespace(map=lambda texts: [SimpleNamespace(spans=spans(t)) for t in texts])
    with patch.object(entities, "ner_tagger", return_value=tagger), patch.object(entities, "normalize", return_value=NAME):
        assert entities.run_ner(None, tid) == 51
        with SessionLocal.begin() as db:
            ids = list(db.scalars(select(Entity.id).order_by(Entity.id)))
            first = splits.separate(db, [tid], NAME, NAME, "ресторан", "ORG", ids[1:13])
            second = splits.separate(db, [tid], NAME, NAME, "город", "LOC", ids[13:17])
            expected = {NAME: 35, first["label"]: 12, second["label"]: 4}
            verify(db, tid, expected)
        assert entities.run_ner(None, tid) == 51
        with SessionLocal.begin() as db:
            items = verify(db, tid, expected)
            assert not any(g["pending"] for g in splits.groups(db, [tid]))
            with patch("app.services.jobs.enqueue"):
                d = dict_build.build_dictionary(db, "Имена", dict_build.name_groups(items), "")
                did = d.id
        matching.run_match(None, did)
        with SessionLocal.begin() as db, patch("app.services.jobs.enqueue"):
            rows = db.execute(select(DictionaryEntry.surface, func.count()).join(Hit)
                              .where(Hit.dictionary_id == did).group_by(DictionaryEntry.surface))
            assert dict(rows.all()) == expected
            splits.undo(db, [tid], first["key"])
            splits.undo(db, [tid], second["key"])
            assert entities.mentions(db, [tid], NAME)["total"] == 51
            db.add(EntityOverride(norm=NAME, etype="PER"))
            eid = db.scalar(select(Entity.id).order_by(Entity.id))
            other = splits.separate(db, [tid], NAME, NAME, "", "PER", [eid])
            assert sorted(n["count"] for n in entities.persons_network(db, [tid])["nodes"]) == [1, 50]
            try:
                splits.separate(db, [], NAME, NAME, "чужая выборка", "PER", [eid])
            except ValueError:
                pass
            else:
                raise AssertionError("Selection boundary")
            splits.undo(db, [tid], other["key"])
            assert entities.mentions(db, [tid], NAME)["total"] == 51

            moved = splits.separate(db, [tid], NAME, NAME, "проверка", "LOC", [eid])
            first_sentence = db.scalar(select(SentenceRow).where(SentenceRow.idx == 0))
            first_sentence.idx = 55
        entities.run_ner(None, tid)
        with SessionLocal.begin() as db:
            assert entities.mentions(db, [tid], moved["label"])["total"] == 1
            row = db.scalar(select(SentenceRow).where(SentenceRow.idx == 55))
            row.idx = 56
            db.add(SentenceRow(text_id=tid, idx=57, paragraph_idx=1, text=row.text, n_words=2,
                               tree_depth=1, n_clauses=1, sent_type="simple"))
        entities.run_ner(None, tid)
        with SessionLocal.begin() as db, patch("app.services.jobs.enqueue"):
            pending, = splits.groups(db, [tid])[0]["pending"]
            assert len(pending["choices"]) == 2
            splits.reconnect(db, [tid], pending["id"], pending["choices"][1][0])
            assert entities.mentions(db, [tid], moved["label"])["sentences"][0]["idx"] == 57
            splits.undo(db, [tid], moved["key"])
            assert db.get(EntityOverride, NAME).etype == "PER"


if __name__ == "__main__":
    assert "@guest-db:5432/guest_temp" in settings.guest_database_url
    assert "@db:5432/guest_preview" in settings.sqlalchemy_url
    sid = guests.create()
    try:
        with guests.database(sid):
            run()
        print("Mention splits, NER, dictionary, geography, network, export and undo OK")
    finally:
        guests.finish(sid)
