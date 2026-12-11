"""Перед открытым тестированием: отзывы, «кто загрузил» и предупреждение при удалении, статус резервных копий."""

import io
import os

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="нужен TEST_DATABASE_URL")


@pytest.fixture(scope="module")
def app_client():
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import text

    from app.db import engine
    from app.services.accounts import create

    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
    command.upgrade(Config("alembic.ini"), "head")
    return {name: create(name, "registered-test-pass") for name in ("Анна", "Борис")}


@pytest.fixture(autouse=True)
def tester_password(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "tester_password", "testers-pass")


def _login(name, password="registered-test-pass"):
    from fastapi.testclient import TestClient

    from app.main import app

    c = TestClient(app)
    c.post("/login", data={"username": name, "password": password, "next": "/"})
    return c


def test_registered_login(app_client):
    assert _login("x", "testers-pass").get("/texts", follow_redirects=False).status_code == 303
    assert _login("Анна", "wrong").get("/texts", follow_redirects=False).status_code == 303  # неверный пароль
    assert _login("admin", "testers-pass").get("/texts", follow_redirects=False).status_code == 303  # не администратор
    assert _login("admin", "test-password").get("/texts").status_code == 200
    assert "Анна" in _login("  Анна   ").get("/texts").text


def test_feedback_flow(app_client):
    from app.db import SessionLocal
    from app.models import Feedback

    registered = _login("Анна")
    assert "data-feedback" not in registered.get("/texts").text
    for path in ("/feedback", "/export/feedback.xlsx"):
        assert registered.get(path).status_code == 403
    assert registered.post("/feedback", data={"text": "x"}).status_code == 403
    c = _login("admin", "test-password")
    page = c.get("/texts")
    assert 'id="fb-dialog"' in page.text and "data-feedback" in page.text
    r = c.post("/feedback", data={"text": "Не нашлось слово «запах»", "kind": "error", "page": "/analysis?tab=conc"},
               follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/analysis?tab=conc"
    r = c.post("/feedback", data={"text": "x", "page": "https://evil.example/"}, follow_redirects=False)
    assert r.headers["location"] == "/"  # на чужой сайт не уводим
    assert c.post("/feedback", data={"text": "  ", "page": "/"}, follow_redirects=False).status_code == 303
    with SessionLocal() as s:
        fbs = s.query(Feedback).order_by(Feedback.id).all()
        assert len(fbs) == 2 and fbs[0].author == "admin" and fbs[0].kind == "error" and fbs[0].status == "new"
        fid = fbs[0].id
    lst = c.get("/feedback")
    assert "Не нашлось слово" in lst.text and "новых: 2" in c.get("/texts").text
    c.post(f"/feedback/{fid}", data={"status": "done", "reply": "исправлено в 0.18.3"})
    with SessionLocal() as s:
        f = s.get(Feedback, fid)
        assert f.status == "done" and f.reply == "исправлено в 0.18.3"
    assert "исправлено в 0.18.3" in c.get("/feedback?status=done").text
    x = c.get("/export/feedback.xlsx")
    assert x.status_code == 200 and x.content[:2] == b"PK"


def test_registered_materials_are_isolated_and_expire(app_client):
    from datetime import datetime, timedelta, timezone

    from app.db import SessionLocal
    from app.models import Corpus, Dictionary, TextDoc
    from app.services.accounts import database, purge

    anna = _login("Анна")
    anna.post("/texts/upload", files=[("files", ("a.txt", io.BytesIO("Мама мыла раму.".encode("utf-8")), "text/plain"))],
              data={"f_names": ["a.txt"], "f_titles": ["Рама"]})
    anna.post("/corpora", data={"name": "Корпус Анны", "description": ""})
    anna.post("/dictionaries", data={"name": "Словарь Анны", "words": "рама"})
    with database(app_client["Анна"]), SessionLocal() as s:
        t = s.query(TextDoc).filter_by(title="Рама").one()
        c = s.query(Corpus).filter_by(name="Корпус Анны").one()
        d = s.query(Dictionary).filter_by(name="Словарь Анны").one()
        assert t.created_by == c.created_by == d.created_by == "Анна"
        text_id = t.id
        t.created_at = datetime.now(timezone.utc) - timedelta(days=3, seconds=1)
        s.commit()
        purge(s)
        assert s.get(TextDoc, text_id) is None
        assert s.get(Dictionary, d.id) is not None
    boris = _login("Борис")
    assert boris.get(f"/texts/{text_id}").status_code == 404
    assert "Корпус Анны" not in boris.get("/corpora").text
    assert "Словарь Анны" not in boris.get("/dictionaries").text
    assert "Словарь Анны" in _login("Анна").get("/dictionaries").text


def test_backup_status(tmp_path, monkeypatch):
    import os as _os
    import time

    from app.config import settings
    from app.web.pages import backup_status

    monkeypatch.setattr(settings, "backup_dir", str(tmp_path / "нет"))
    assert backup_status() is None
    monkeypatch.setattr(settings, "backup_dir", str(tmp_path))
    assert backup_status() == {"n": 0}
    old, new = tmp_path / "tolstoy-2026-10-01_0300.dump", tmp_path / "tolstoy-2026-11-02_0300.dump"
    old.write_bytes(b"x" * 10)
    new.write_bytes(b"x" * 2_000_000)
    _os.utime(old, (time.time() - 5 * 86400,) * 2)
    st = backup_status()
    assert st["n"] == 2 and st["name"] == new.name and st["size_mb"] == 1.9 and not st["stale"]
    _os.utime(new, (time.time() - 3 * 86400,) * 2)
    assert backup_status()["stale"]


def test_feedback_priority_and_delete(app_client):
    import io as _io

    import openpyxl

    from app.db import SessionLocal
    from app.models import Feedback

    c = _login("admin", "test-password")
    with SessionLocal() as s:
        s.query(Feedback).delete()
        s.commit()
    for t in ("первый", "второй", "третий"):
        c.post("/feedback", data={"text": t, "kind": "idea", "page": "/"})
    with SessionLocal() as s:
        ids = {f.text: f.id for f in s.query(Feedback)}
        assert {f.priority for f in s.query(Feedback)} == {"normal"}
    c.post(f"/feedback/{ids['третий']}", data={"status": "new", "priority": "urgent", "reply": "", "back": "sort=date"},
           follow_redirects=False)
    r = c.post(f"/feedback/{ids['второй']}", data={"status": "done", "priority": "important", "reply": "сделано",
                                                   "back": "status=new&evil=1"}, follow_redirects=False)
    assert r.headers["location"].startswith("/feedback?status=new#fb")  # лишние параметры не переносятся
    page = c.get("/feedback").text  # по срочности: срочный сверху, сделанный — внизу
    assert page.index("третий") < page.index("первый") < page.index("второй")
    assert "срочно (1)" in page
    assert "третий" in c.get("/feedback?priority=urgent").text and "первый" not in c.get("/feedback?priority=urgent").text
    x = c.get("/export/feedback.xlsx")
    ws = openpyxl.load_workbook(_io.BytesIO(x.content))["Отзывы"]
    head = [cell.value for cell in ws[1]]
    assert "Срочность" in head and "срочно" in [row[head.index("Срочность")] for row in ws.iter_rows(min_row=2, values_only=True)]
    c.post(f"/feedback/{ids['первый']}/delete", data={"back": ""})
    c.post("/feedback-clear", data={"back": ""})  # удаляет «сделано» («второй»)
    with SessionLocal() as s:
        assert [f.text for f in s.query(Feedback)] == ["третий"]
