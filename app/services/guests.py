"""Temporary guest databases, session lifecycle and serialized quota enforcement."""
from __future__ import annotations

import re
import secrets
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from functools import lru_cache

from fastapi import HTTPException
from sqlalchemy import create_engine, delete, func, select, text, update
from sqlalchemy.engine import make_url

from app.config import settings
from app.db import Base, SessionLocal, workspace_database
from app.models import Dictionary, Job, StopList, TextDoc

IDLE = timedelta(minutes=30)
WORD = re.compile(r"[^\W_]+(?:[-’'][^\W_]+)*", re.UNICODE)
SID = re.compile(r"[0-9a-f]{32}\Z")
ACTIVE = ("queued", "running")
TEXT_LIMIT = 10000
SESSION_TEXT_LIMIT = 5
SESSION_WORD_LIMIT = 25000
DICTIONARY_LIMIT = 20
SESSION_DICTIONARY_LIMIT = 5
MATERIAL_STOP_LIST = "Гостевые стоп-слова"


def now():
    return datetime.now(timezone.utc)


def words(value: str) -> list[str]:
    return WORD.findall(value)


def unique_words(value: str) -> list[str]:
    return list(dict.fromkeys(w.lower() for w in words(value)))


@lru_cache(maxsize=1)
def guest_engine():
    if not settings.guest_database_url:
        raise HTTPException(503, "Гостевой режим пока недоступен")
    url = make_url(settings.guest_database_url)
    main = make_url(settings.sqlalchemy_url)
    if (url.host, url.port or 5432, url.database) == (main.host, main.port or 5432, main.database):
        raise RuntimeError("GUEST_DATABASE_URL must point to a separate database")
    return create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=10)


def initialize():
    with guest_engine().begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(781926410)"))
        conn.execute(text("""CREATE TABLE IF NOT EXISTS public.guest_sessions (
            id varchar(32) PRIMARY KEY,
            created_at timestamptz NOT NULL DEFAULT now(),
            last_activity timestamptz NOT NULL DEFAULT now(),
            closing boolean NOT NULL DEFAULT false
        )"""))


def schema_name(sid):
    if not isinstance(sid, str) or not SID.fullmatch(sid):
        raise HTTPException(410, "Гостевая сессия завершена. Начните заново.")
    return "guest_" + sid


def lock_key(sid):
    schema_name(sid)
    return int(sid[:15], 16) + 1


def database(sid):
    return workspace_database(guest_engine(), schema_name(sid), guest=True)


@contextmanager
def shared_lock(sid):
    with guest_engine().connect() as conn:
        conn.execute(text("SELECT pg_advisory_lock_shared(:key)"), {"key": lock_key(sid)})
        conn.commit()
        try:
            yield conn
        finally:
            conn.rollback()
            conn.execute(text("SELECT pg_advisory_unlock_shared(:key)"), {"key": lock_key(sid)})
            conn.commit()


def has_jobs(db):
    return bool(db.scalar(select(Job.id).where(Job.status.in_(ACTIVE)).limit(1)))


@contextmanager
def lease(sid, *, touch=True):
    """Keep the session schema alive and serialize web requests for this guest."""
    schema_name(sid)
    with shared_lock(sid) as control:
        row = control.execute(text("SELECT * FROM public.guest_sessions WHERE id=:sid FOR UPDATE"), {"sid": sid}).mappings().first()
        if not row or row["closing"]:
            raise HTTPException(410, "Гостевая сессия завершена. Начните заново.")
        if row["last_activity"] + IDLE <= now():
            with database(sid), SessionLocal() as db:
                if not has_jobs(db):
                    raise HTTPException(410, "Прошло 30 минут бездействия. Начните новую сессию.")
        if touch:
            control.execute(text("UPDATE public.guest_sessions SET last_activity=now() WHERE id=:sid"), {"sid": sid})
        yield control
        control.commit()


@contextmanager
def access(sid, *, touch=True):
    with lease(sid, touch=touch) as control, database(sid), SessionLocal() as db:
        yield db, control


def create():
    sid = secrets.token_hex(16)
    schema = schema_name(sid)
    initialize()
    with guest_engine().begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        conn.execute(text("SELECT set_config('search_path', :schema, true)"), {"schema": schema})
        Base.metadata.create_all(conn, checkfirst=False)
        conn.execute(text("INSERT INTO public.guest_sessions(id) VALUES (:sid)"), {"sid": sid})
    return sid


def finish(sid):
    # Idempotent, including an expired cookie. Cancel running work before removing data.
    schema_name(sid)
    with shared_lock(sid) as control, database(sid):
        row = control.execute(text("SELECT id FROM public.guest_sessions WHERE id=:sid FOR UPDATE"), {"sid": sid}).first()
        if row:
            control.execute(text("UPDATE public.guest_sessions SET closing=true WHERE id=:sid"), {"sid": sid})
            with SessionLocal() as db:
                db.execute(update(Job).where(Job.status == "running").values(cancel_requested=True))
                db.execute(update(Job).where(Job.status == "queued").values(status="cancelled"))
                db.commit()
            control.commit()
    cleanup_one(sid)


def cleanup_one(sid):
    schema = schema_name(sid)
    with guest_engine().connect() as conn:
        acquired = conn.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": lock_key(sid)})
        conn.commit()
        if not acquired:
            return False
        try:
            row = conn.execute(text("SELECT * FROM public.guest_sessions WHERE id=:sid FOR UPDATE"), {"sid": sid}).mappings().first()
            if not row:
                return False
            if not row["closing"]:
                if row["last_activity"] + IDLE > now():
                    return False
                with database(sid), SessionLocal() as db:
                    if has_jobs(db):
                        return False
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            conn.execute(text("DELETE FROM public.guest_sessions WHERE id=:sid"), {"sid": sid})
            conn.commit()
            return True
        finally:
            conn.rollback()
            conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": lock_key(sid)})
            conn.commit()


def session_ids():
    with guest_engine().connect() as conn:
        return list(conn.scalars(text("SELECT id FROM public.guest_sessions ORDER BY created_at")))


def cleanup():
    return sum(cleanup_one(sid) for sid in session_ids())


def state(db):
    texts = list(db.scalars(select(TextDoc).order_by(TextDoc.id)))
    dictionaries = list(db.scalars(select(Dictionary).order_by(Dictionary.id)))
    jobs = list(db.scalars(select(Job).where(Job.status.in_((*ACTIVE, "error"))).order_by(Job.id)))
    stop = material_stop_list(db)
    return {
        "texts": [{"id": t.id, "title": t.title, "count": len(words(t.raw_text)), "status": t.status} for t in texts],
        "dictionaries": [{"id": d.id, "title": d.name, "count": len(d.entries)} for d in dictionaries],
        "stopwords": ", ".join(stop.words) if stop else "",
        "busy": any(j.status in ACTIVE for j in jobs),
        "jobs": [{"id": j.id, "title": j.title, "status": j.status, "progress": j.progress,
                  "message": "Ошибка анализа. Удалите материал и попробуйте снова." if j.status == "error" else j.message} for j in jobs],
        "ready": any(t.status == "ready" for t in texts),
    }


def material_stop_list(db):
    return db.scalar(select(StopList).where(StopList.name == MATERIAL_STOP_LIST))


class MaterialLimit(HTTPException):
    def __init__(self, detail):
        super().__init__(422, detail)


def check_dictionary(db, dictionary, *, new=False):
    if not db.info.get("guest_workspace"):
        return
    if new:
        check_material_capacity(db, [], 1, require_idle=False)
    if len(dictionary.entries) > DICTIONARY_LIMIT:
        raise MaterialLimit("В гостевом словаре допустимо до 20 уникальных слов")


def check_material_capacity(db, text_counts, dictionary_count, *, require_idle=True):
    if require_idle and has_jobs(db):
        raise HTTPException(409, "Дождитесь завершения текущего анализа")
    if text_counts:
        existing = list(db.scalars(select(TextDoc.raw_text)))
        if len(existing) + len(text_counts) > SESSION_TEXT_LIMIT:
            raise MaterialLimit("Допустимо не больше 5 текстов за сессию")
        if sum(len(words(value)) for value in existing) + sum(text_counts) > SESSION_WORD_LIMIT:
            raise MaterialLimit(f"Суммарный объём гостевых текстов не должен превышать {SESSION_WORD_LIMIT} слов")
    if dictionary_count:
        count = db.scalar(select(func.count()).select_from(Dictionary))
        if count + dictionary_count > SESSION_DICTIONARY_LIMIT:
            raise MaterialLimit("Допустимо не больше 5 словарей за сессию")


def validate_text(body, title, word_limit):
    if "\x00" in body or "\x00" in title:
        raise HTTPException(422, "Текст должен быть в UTF-8, без нулевых символов, размером до 5 МБ")
    if len(body.encode("utf-8")) > 5 * 1024 * 1024:
        raise MaterialLimit("Размер текста ограничен 5 МБ")
    count = len(words(body))
    if count > word_limit:
        raise MaterialLimit(f"В одном тексте допустимо до {word_limit} слов")
    if not count:
        raise HTTPException(422, f"Каждый текст должен содержать от 1 до {word_limit} слов")
    return count


def dictionary_words(body, title=""):
    entries = unique_words(body)
    if "\x00" in title or "\x00" in body:
        raise HTTPException(422, "Удалите нулевые символы из словаря")
    if len(entries) > DICTIONARY_LIMIT:
        raise MaterialLimit("В словаре допустимо до 20 уникальных слов")
    if not entries:
        raise HTTPException(422, "Каждый словарь должен содержать от 1 до 20 уникальных слов")
    if any(len(word) > 255 for word in entries):
        raise MaterialLimit("Слово словаря слишком длинное (максимум 255 символов)")
    return entries


def add_materials(db, payload):
    from app.services.dictionaries import create_dictionary
    from app.services.ingest import create_text

    # Validate every item before writing anything; API requests cannot bypass the browser limits.
    text_counts = [validate_text(item.body, item.title, TEXT_LIMIT) for item in payload.texts]
    entries = [dictionary_words(item.body, item.title) for item in payload.dictionaries]
    if payload.stopwords is not None and "\x00" in payload.stopwords:
        raise HTTPException(422, "Удалите нулевые символы из стоп-слов")
    check_material_capacity(db, text_counts, len(entries))
    existing = set(db.scalars(select(Dictionary.name)))
    for item, surfaces in zip(payload.dictionaries, entries):
        name = item.title.strip() or "Словарь"
        base, number = name, 2
        while name in existing:
            name = f"{base} ({number})"
            number += 1
        existing.add(name)
        create_dictionary(db, name, [{"surface": word} for word in surfaces], settings={"no_categories": True})
    for item in payload.texts:
        create_text(db, filename="guest.txt", data=item.body.encode("utf-8"), title=item.title or "Текст")
    if payload.stopwords is not None:
        stop = material_stop_list(db)
        if stop is None and payload.stopwords.strip():
            stop = StopList(name=MATERIAL_STOP_LIST)
            db.add(stop)
        if stop is not None:
            stop.words = unique_words(payload.stopwords)
    db.commit()


def remove_material(db, kind, item_id):
    if has_jobs(db):
        raise HTTPException(409, "Дождитесь завершения анализа перед удалением материала")
    model = TextDoc if kind == "texts" else Dictionary
    if db.get(model, item_id) is None:
        raise HTTPException(404, "Материал не найден")
    db.execute(delete(model).where(model.id == item_id))
    # Finished tasks must not keep an obsolete error/title after a material is removed.
    for job in db.scalars(select(Job)):
        params = job.params or {}
        if ((kind == "texts" and (params.get("text_id") == item_id or params.get("text_ids") == [item_id]))
                or (kind == "dictionaries" and params.get("dictionary_id") == item_id)):
            db.delete(job)
    db.commit()
