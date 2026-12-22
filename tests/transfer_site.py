"""Container half of check_installation_transfer.py. Never run against a regular workspace."""
import base64
from contextlib import contextmanager, nullcontext
from datetime import timedelta
import hashlib
from http.cookiejar import CookieJar
from io import BytesIO
import json
import socket
import sys
import threading
import time
from urllib.parse import urlencode
from urllib.request import build_opener, HTTPCookieProcessor, Request
from uuid import uuid4

from openpyxl import load_workbook
from sqlalchemy import func, select, text
import uvicorn

from app.config import settings
from app.db import SessionLocal, engine
from app.models import (Corpus, CustomMap, Dictionary, DictionaryEntry, Hit, ManualRule,
                        MentionSplit, SentenceRow, TextDoc)
from app.services import accounts, custom_maps, dictionaries, entities, geo, ingest
from app.services.selection import from_params
from app.web.epochs import context as epochs
from check_settings_persistence import BODY, PASSWORD, POINT, drain, seed

PATH = "/settings-archive"
TITLE = "Контрольный словарь"


@contextmanager
def server():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        app = uvicorn.Server(uvicorn.Config("app.main:app", log_level="warning"))
        thread = threading.Thread(target=app.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(150):
                if app.started:
                    break
                time.sleep(.1)
            assert app.started
            yield "http://127.0.0.1:" + str(sock.getsockname()[1])
        finally:
            app.should_exit = True
            thread.join(timeout=5)


class Client:
    def __init__(self, base, admin=False):
        self.base = base
        self.opener = build_opener(HTTPCookieProcessor(CookieJar()))
        if admin:
            user, password = settings.admin_username, settings.admin_password
            self.uid = None
        else:
            user, password = "transfer_" + uuid4().hex, PASSWORD
            self.uid = accounts.create(user, password)
        page = self.call("/login", dict(username=user, password=password, next=PATH))
        assert b"archive-upload" in page and "/help/guide#архив-правок-и-словарей".encode() in page
        assert 'id="архив-правок-и-словарей"'.encode() in self.call("/help/guide")

    def workspace(self):
        return accounts.database(self.uid) if self.uid else nullcontext()

    def call(self, path, fields=None, blob=None):
        headers = {}
        payload = None
        if blob:
            boundary = uuid4().hex
            headers["Content-Type"] = "multipart/form-data; boundary=" + boundary
            parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                     for k,v in fields.items()]
            parts += [f'--{boundary}\r\nContent-Disposition: form-data; name="archive"; filename="case.qvsettings"\r\n'
                      'Content-Type: application/zip\r\n\r\n'.encode(), blob, f'\r\n--{boundary}--\r\n'.encode()]
            payload = b"".join(parts)
        elif isinstance(fields, list):
            headers["Content-Type"] = "application/json"
            payload = json.dumps(fields).encode()
        elif fields:
            payload = urlencode(fields).encode()
        with self.opener.open(Request(self.base + path, data=payload, headers=headers), timeout=60) as response:
            return response.read()

    def preview(self, blob, options):
        result = json.loads(self.call(PATH + "/plan", {"options": json.dumps(options)}, blob))
        assert "token" in result, result
        return result


def prepare_source(client):
    with client.workspace():
        seed()
        with SessionLocal.begin() as db:
            db.get(CustomMap, "map").points = [dict(POINT, kind="city", entity="")]
            if client.uid:
                geo.set_place(db, "Петровка", "coords", "52, 40", scope="corpus:2")
            d = dictionaries.create_dictionary(db, TITLE, [
                dict(surface="Пьер", upos="PROPN", category="Имена", comment="Ручная правка"),
                dict(surface="Иван вошёл", category="Сочетания")],
                settings={"count_names": True, "corpus_ids": [1]})
            d.settings = {**d.settings, "names_ok_entries": [d.entries[0].id]}
            did = d.id
        drain()
    return client.call(PATH + "/download", dict(target="all", dictionaries=did, maps=1, mentions=1))


def prepare_target(client, edited):
    with client.workspace():
        with SessionLocal.begin() as db:
            db.add_all([Corpus(id=7, name="Корпус 1"), Corpus(id=8, name="Корпус 2")])
            # Distinct sequence offsets exercise reference remapping, not just the SQL content.
            for table in ("texts", "dictionaries", "dictionary_entries", "entities"):
                db.execute(text("SELECT setval(pg_get_serial_sequence(:table, 'id'), 100)"), {"table":table})
            db.flush()
            for cid, end in [(8, "Петровка — деревня в России."), (7, "Петровка — улица в Москве.")]:
                body = BODY + end
                if edited and cid == 7:
                    body = "Началась новая глава. " + body
                ingest.create_text(db, filename=f"renamed-{cid}.txt", data=body.encode(), corpus_ids=[cid])
        drain()
        with SessionLocal.begin() as db:
            ids = [db.get(Corpus, cid).texts[0].id for cid in (7,8)]
            if client.uid:
                now = db.scalar(select(func.now()))
                for tid, hours in zip(ids, (71,70)):
                    db.get(TextDoc, tid).created_at = now - timedelta(hours=hours)
        return ids


def snapshot(client, ids, cids):
    results = {}
    with client.workspace(), SessionLocal() as db:
        d = db.scalar(select(Dictionary).where(Dictionary.name == TITLE))
        assert d and d.matched_at and d.settings["corpus_ids"] == [cids[0]]
        assert d.settings["names_ok_entries"] == [d.entries[0].id]
        assert d.entries[1].phrase and d.entries[0].comment == "Ручная правка"
        results["entries"] = [(e.surface, e.category, e.lemma, e.verified, e.comment, e.phrase) for e in d.entries]
        hits = db.execute(select(DictionaryEntry.surface, Hit.form, SentenceRow.text, Hit.text_id)
                          .join(Hit, Hit.entry_id == DictionaryEntry.id)
                          .join(SentenceRow, SentenceRow.id == Hit.sentence_id).where(Hit.dictionary_id == d.id))
        results["hits"] = sorted((word, form, sentence, ids.index(tid)) for word, form, sentence, tid in hits)
        assert len(results["hits"]) == 3 and {h[-1] for h in results["hits"]} == {0}
        for n, (tid,cid) in enumerate(zip(ids,cids)):
            sel = from_params(db, {"corpus_id": cid, "texts": [tid]})
            index = entities.entity_index(db, sel.ids)["items"]
            names = {item["name"]: (item["etype"], item["count"]) for item in index}
            assert names["Пьер" if n else "Безухов"] == ("PER", 2) and "Москва" not in names
            if not n:
                assert names["Иван (первый)"] == ("PER", 1)
            results[f"names{n}"] = names
            points = geo.place_map(db, sel.ids)["points"]
            place = next(p for p in points if p["name"] == "Петровка")
            results[f"place{n}"] = (place["lat"], place["lon"], place["count"])
            assert place["lat"] == (52 if n and client.uid else 55.75)
        sel = from_params(db, {"corpus_id": cids[0], "texts": [ids[0]]})
        chart = db.scalars(select(CustomMap)).one()
        assert custom_maps.pins(db, sel) == {"text": chart.id, "corpus": chart.id}
        results["epochs"] = {k: (v["year"], v["layer"]) for k,v in epochs(db, sel)["pins"].items()}
        assert results["epochs"] == {"text": (1812,1815), "corpus": (1812,1815)}
        image = client.call("/api/custom-maps/" + chart.id + "/image")
        assert image == chart.image
        results["map"] = [chart.title, hashlib.sha256(image).hexdigest(), chart.points]
        split = db.scalars(select(MentionSplit)).one()
        assert split.entity_id and split.text_id == ids[0]
        results["split"] = (split.context, split.label, split.start_char, split.end_char)
        keys = dict(texts=ids, corpora=cids, dictionary=d.id, map=chart.id)
    book = load_workbook(BytesIO(client.call("/export/entity-mentions.xlsx?texts=" + str(ids[0]),
                                             ["Безухов", "Иван (первый)"])), read_only=True)
    results["xlsx"] = [list(r[2:]) for r in list(book["Предложения"].values)[1:]]
    book.close()
    assert len(results["xlsx"]) == 3
    return dict(ids=keys, results=results)


def restore(client, blob, edited=False):
    ids = prepare_target(client, edited)
    with client.workspace(), SessionLocal() as db:
        uploads = [db.get(TextDoc, tid).created_at for tid in ids]
    review = json.loads(client.call(PATH + "/review", {}, blob))
    assert "error" not in review, review
    assert {c["default"] for c in review["groups"]} == {7,8}
    assert not review["dictionaries"][0]["missing"]
    targets = {d["ref"]: d["default"] for d in review["texts"]}
    assert targets == {"t1": None if edited else ids[0], "t2": ids[1]}, targets
    targets["t1"] = ids[0]
    options = dict(texts=targets, corpora={c["ref"]:c["default"] for c in review["groups"]},
                   sections=review["sections"])
    plan = client.preview(blob, options)
    assert not plan["conflicts"]
    if edited:
        assert len(plan["changed"]) == 1
        issue = next(i for i in plan["issues"] if "choices" in i)
        assert len(issue["choices"]) == 2
        result = client.call(PATH + "/restore", dict(options=json.dumps(options), token=plan["token"]), blob)
        assert "Подтвердите применение".encode() in result
        with client.workspace(), SessionLocal() as db:
            assert db.scalar(select(ManualRule)) is None
        options.update(confirm_changed=True, choices={issue["ref"]:issue["choices"][1]["id"]})
        plan = client.preview(blob, options)
        assert not any("choices" in i for i in plan["issues"])
    else:
        assert not plan["changed"] and not plan["issues"], plan
    result = client.call(PATH + "/restore", dict(options=json.dumps(options), token=plan["token"], selected=0), blob)
    assert "Применено правок".encode() in result and "Восстановлено словарей".encode() in result, result[:500]
    with client.workspace():
        drain()
        if edited:
            with SessionLocal() as db:
                assert db.scalar(select(MentionSplit.entity_id)) == issue["choices"][1]["id"]
    with client.workspace(), SessionLocal() as db:
        assert uploads == [db.get(TextDoc, tid).created_at for tid in ids]
    repeated = client.preview(blob, options)
    assert not repeated["counts"].get("new") and not repeated["conflicts"], repeated
    return snapshot(client, ids, [7,8])


def check_deadlines(client, ids):
    with client.workspace(), SessionLocal() as db:
        start = db.get(TextDoc, ids[0]).created_at
        assert db.get(TextDoc, ids[1]).created_at == start + timedelta(hours=1)
        deadline = start + timedelta(hours=72)
        accounts.purge(db, deadline - timedelta(microseconds=1))
        assert db.scalar(select(MentionSplit)) and db.scalar(select(CustomMap))
        accounts.purge(db, deadline)
        assert not db.get(TextDoc, ids[0]) and db.get(TextDoc, ids[1])
        assert not db.scalar(select(ManualRule).where(ManualRule.text_id == ids[0]))
        assert not db.scalar(select(MentionSplit)) and db.scalar(select(CustomMap))
        accounts.purge(db, deadline + timedelta(hours=1))
        for model in (TextDoc, ManualRule, CustomMap):
            assert not db.scalar(select(model))


def run(base, role, cluster):
    report = {"cluster":cluster}
    if role == "source":
        report["archives"] = {}
        for name in ("personal", "admin"):
            client = Client(base, admin=name == "admin")
            archive = prepare_source(client)
            report["archives"][name] = base64.b64encode(archive).decode("ascii")
            report[name] = snapshot(client, [1,2], [1,2])
    else:
        archives = {k: base64.b64decode(v, validate=True) for k,v in json.load(sys.stdin).items()}
        personal, admin = Client(base), Client(base, admin=True)
        report["personal"] = restore(personal, archives["personal"])
        report["admin"] = restore(admin, archives["admin"])
        # Personal corpus coordinates must never become an admin-wide location.
        mixed = admin.preview(archives["personal"], dict(
            texts={"t1":102, "t2":101}, corpora={"c1":7, "c2":8}, sections=["place"]))
        assert len(mixed["issues"]) == 1 and "администратора" in mixed["issues"][0]["reason"]
        assert not mixed["conflicts"]
        changed = Client(base)
        edited = restore(changed, archives["personal"], edited=True)
        assert edited["results"] == report["personal"]["results"]
        check_deadlines(personal, report["personal"]["ids"]["texts"])
        assert snapshot(admin, report["admin"]["ids"]["texts"], [7,8]) == report["admin"]
        assert snapshot(changed, edited["ids"]["texts"], [7,8]) == edited
    print("TRANSFER_RESULT " + json.dumps(report, ensure_ascii=True))


if __name__ == "__main__":
    if not __debug__ or (engine.url.host, engine.url.database, engine.url.username) != ("db", "guest_preview", "guest_preview"):
        raise RuntimeError("Disposable Compose database required")
    if sys.argv[1:] not in (["source"], ["target"]):
        raise RuntimeError("Use check_installation_transfer.py")
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "0020"
        assert not conn.scalar(text("SELECT EXISTS (SELECT 1 FROM accounts) OR EXISTS (SELECT 1 FROM texts)"))
        cluster = str(conn.scalar(text("SELECT system_identifier FROM pg_control_system()")))
    with server() as base:
        run(base, sys.argv[1], cluster)
