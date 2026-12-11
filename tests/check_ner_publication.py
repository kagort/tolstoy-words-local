"""Verify that the map never reads a partly published NER result in the test database."""

from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.models import Entity, SentenceRow, TextDoc
from app.services import entities, geo, guests
from app.services.jobs import JobCancelled

assert "@guest-db:5432/guest_temp" in settings.guest_database_url
assert "@db:5432/guest_preview" in settings.sqlalchemy_url


def main():
    name = "Россия"
    sentence = name + "."
    span = SimpleNamespace(type="LOC", start=0, stop=len(name))
    tagger = SimpleNamespace(map=lambda texts: [SimpleNamespace(spans=[span]) for _ in texts])
    sid = guests.create()
    try:
        with guests.database(sid):
            with SessionLocal.begin() as db:
                doc = TextDoc(title="Проверка карты", raw_text=" ".join([sentence] * 4), status="ready")
                db.add(doc)
                db.flush()
                tid = doc.id
                db.add_all(SentenceRow(text_id=tid, idx=idx, paragraph_idx=1, text=sentence, n_words=1,
                                       tree_depth=1, n_clauses=1, sent_type="simple") for idx in range(1, 5))
                first = db.scalar(select(SentenceRow.id).where(SentenceRow.text_id == tid, SentenceRow.idx == 1))
                db.add(Entity(text_id=tid, sentence_id=first, etype="LOC", start_char=0, end_char=len(name),
                              surface=name, norm=name))

            def counts():
                with SessionLocal() as db:
                    places = geo.place_map(db, [tid])
                    point = next(row for row in places["points"] if row["name"] == name)
                    country = next(row for row in places["countries"] if row["cc"] == "RU")
                    return point["count"], country["self"], entities.mentions(db, [tid], name)["total"]

            def cancel_after_second_batch(job_id, progress, message):
                assert counts() == (1, 1, 1)
                if progress >= 0.5:
                    raise JobCancelled()

            with patch.object(entities, "BATCH", 1), patch.object(entities, "ner_tagger", return_value=tagger):
                try:
                    with patch.object(entities, "set_progress", side_effect=cancel_after_second_batch):
                        entities.run_ner(1, tid)
                except JobCancelled:
                    pass
                else:
                    raise AssertionError("Cancelled extraction should roll back")
                assert counts() == (1, 1, 1)

                snapshots = []
                with patch.object(entities, "set_progress", side_effect=lambda *args: snapshots.append(counts())):
                    assert entities.run_ner(1, tid) == 4
                assert snapshots == [(1, 1, 1)] * 4
                assert counts() == (4, 4, 4)
        print("Map, country summary and mentions stay consistent during NER and after cancellation or completion.")
    finally:
        guests.finish(sid)


if __name__ == "__main__":
    main()
