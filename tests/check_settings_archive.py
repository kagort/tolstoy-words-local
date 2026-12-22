"""Integration check for the disposable compose.guest-test.yml database after revision 0020."""
import json
import socket
import threading
import time
from http.cookiejar import CookieJar
from io import BytesIO
from urllib.parse import urlencode
from urllib.request import build_opener, HTTPCookieProcessor, Request
from uuid import uuid4
from zipfile import ZipFile

import uvicorn
from sqlalchemy import select

from app.db import SessionLocal, engine
from app.models import Corpus, Dictionary, Hit, TextDoc
from app.services import accounts, archive_review, dictionaries, jobs, settings_archive
from check_settings_persistence import PASSWORD, seed

if not __debug__ or (engine.url.host, engine.url.database, engine.url.username) != ("db", "guest_preview", "guest_preview"):
    raise RuntimeError("Use the disposable guest preview database only")


def fixture(uid):
    with accounts.database(uid):
        seed()
        with SessionLocal.begin() as db:
            d = dictionaries.create_dictionary(db, "Герои", [
                dict(surface="Пьер", upos="PROPN", category="Персонажи", comment="Первый"),
                dict(surface="Иван вошёл", category="Фразы")],
                description="Контроль", settings={"corpus_ids": [1], "count_names": True}, enqueue_match=False)
            d.settings = {**d.settings, "names_ok_entries": [d.entries[0].id], "matched_texts": [1, 2]}
            db.add(Dictionary(name="Служебный", settings={"quick": True}))
            return d.id


def exercise(uid, did):
    with accounts.database(uid), SessionLocal() as db:
        with settings_archive.export(db, "all", [did]) as out:
            raw = out.read()
            with ZipFile(BytesIO(raw)) as archive:
                read = lambda key: json.loads(archive.read(key + ".json"))
                assert len(read("mentions")) == 1 and len(read("texts")) == 2
                assert len(read("names")) and len(read("geography")) and len(read("epochs"))
                assert read("maps")["pins"] and archive.read("maps/m1.jpg")
                assert "matched_texts" not in read("dictionaries")[0]["settings"]
                assert all("raw_text" not in t and "norm_text" not in t for t in read("texts"))
        for target in ("text:1", "corpus:1", "dictionaries"):
            with settings_archive.export(db, target, [did], False, False) as out:
                docs, groups, lexicons = archive_review.read(out)
                assert len(docs) == (0 if target == "dictionaries" else 1)
                assert len(lexicons[0].entries) == 2
                with ZipFile(out) as z:
                    assert not json.loads(z.read("mentions.json")) and not json.loads(z.read("maps.json"))["images"]
        try:
            settings_archive.export(db, "all", [db.scalar(select(Dictionary.id).where(Dictionary.name == "Служебный"))])
        except ValueError:
            pass
        else:
            raise AssertionError("Quick dictionary exported")
        docs, groups, lexicons = archive_review.read(BytesIO(raw))
        assert all(x["status"] == "Содержание совпадает" for x in archive_review.compare(db, docs))
        assert archive_review.compare(db, docs)[0]["unique"] == 1
        first = db.get(TextDoc, 1)
        original = first.norm_text
        first.norm_text = first.raw_text + " Новая глава."
        db.flush()
        changed = archive_review.compare(db, docs)[0]
        assert changed["unique"] == 0 and changed["mentions"] == 1
        first.norm_text = original
        first.title, first.source_filename = "Другое название", "renamed.txt"
        second = db.get(TextDoc, 2)
        second.norm_text = second.raw_text + " Новая глава."
        db.flush()
        assert [x["status"] for x in archive_review.compare(db, docs)] == [
            "Содержание совпадает", "Содержание отличается"]
    print("Archive sections, scope, renamed and changed files OK")


def http_check(base, username, did):
    client = build_opener(HTTPCookieProcessor(CookieJar()))
    def call(path, fields=None):
        data = urlencode(fields).encode() if fields else None
        with client.open(base + path, data=data, timeout=30) as response:
            return response.read()
    page = call("/login", dict(username=username, password=PASSWORD, next="/settings-archive"))
    assert b"archive-target" in page and "Герои".encode() in page and "Служебный".encode() not in page
    data = call("/settings-archive/download", dict(target="all", dictionaries=did, maps=1, mentions=1))
    def upload(action, content, extra=None, index=0):
        body = (f'--test84\r\nContent-Disposition: form-data; name="selected"\r\n\r\n{index}\r\n'.encode() +
                b'--test84\r\nContent-Disposition: form-data; name="archive"; filename="test.qvsettings"\r\n'
                b'Content-Type: application/zip\r\n\r\n' + content + b'\r\n--test84--\r\n')
        for field, value in (extra or {}).items():
            body = f'--test84\r\nContent-Disposition: form-data; name="{field}"\r\n\r\n{value}\r\n'.encode() + body
        req = Request(base + "/settings-archive/" + action, data=body,
                      headers={"Content-Type": "multipart/form-data; boundary=test84"})
        with client.open(req, timeout=30) as response:
            return response.read()
    assert "error" in json.loads(upload("review", b"invalid"))
    review = json.loads(upload("review", data))
    assert len(review["texts"]) == 2 and review["dictionaries"][0]["copy"]
    call("/places", dict(name="Петровка", action="coords", coords="40, 45", scope="all", back="/settings-archive"))
    options = json.dumps(dict(texts={"t1": 1, "t2": 2}, sections=["place"], mode="replace"))
    plan = json.loads(upload("plan", data, {"options": options}))
    assert len(plan["conflicts"]) == 2
    params = {"options": options, "token": plan["token"]}
    rejected = upload("restore", data, params, index=999).decode()
    assert "Отметьте словари" in rejected
    repeated = json.loads(upload("plan", data, {"options": options}))
    assert repeated["token"] == plan["token"] and len(repeated["conflicts"]) == 2
    assert "Герои (2)".encode() in upload("restore", data, params)
    assert not json.loads(upload("plan", data, {"options": options}))["conflicts"]
    print("HTTP atomic rollback and combined settings + dictionary restore OK")
    print("HTTP login, download, review, invalid archive, restore OK")
    return data


def verify(uid, data):
    with accounts.database(uid):
        jobs.run_pending()
        with SessionLocal() as db:
            restored = db.scalar(select(Dictionary).where(Dictionary.name == "Герои (2)"))
            assert restored.entries[0].comment == "Первый" and restored.entries[1].phrase
            assert restored.settings["names_ok_entries"] == [restored.entries[0].id]
            assert restored.matched_at and db.scalar(select(Hit.id).where(Hit.dictionary_id == restored.id))
    other = accounts.create("archive_" + uuid4().hex, PASSWORD)
    with accounts.database(other), SessionLocal() as db:
        docs, groups, lexicons = archive_review.read(BytesIO(data))
        assert all(x["status"] == "Текст не найден" for x in archive_review.compare(db, docs))
        try:
            archive_review.restore(db, groups, lexicons, [0])
        except ValueError:
            assert not db.scalar(select(Dictionary))
        else:
            raise AssertionError("Missing corpus broadened dictionary scope")
        db.add(Corpus(id=7, name="Корпус 1"))
        db.flush()
        archive_review.restore(db, groups, lexicons, [0])
        copied = db.scalar(select(Dictionary))
        assert copied.settings["corpus_ids"] == [7] and copied.entries[0].comment == "Первый"
        db.commit()
    print("Recount, phrase, entry exceptions and corpus remapping OK")


if __name__ == "__main__":
    username = "export_" + uuid4().hex
    uid = accounts.create(username, PASSWORD)
    did = fixture(uid)
    exercise(uid, did)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        base = "http://127.0.0.1:" + str(sock.getsockname()[1])
        server = uvicorn.Server(uvicorn.Config("app.main:app", log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(.1)
            data = http_check(base, username, did)
        finally:
            server.should_exit = True
            thread.join(timeout=5)
    verify(uid, data)
