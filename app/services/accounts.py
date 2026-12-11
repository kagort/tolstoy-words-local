"""Registered credentials and their isolated, persistent workspaces."""

import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.db import Base, SessionLocal, engine, workspace_database
from app.models import Corpus, Dictionary, EntityAlias, Job, Place, StopList, TextDoc

RETENTION = timedelta(days=3)
ACCOUNT_ID = re.compile(r"[0-9a-f]{32}\Z")


def _login_key(username: str) -> str:
    return " ".join(username.split()).casefold()


def _digest(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1, dklen=32)


def _schema(account_id: str) -> str:
    if not ACCOUNT_ID.fullmatch(account_id):
        raise ValueError("Invalid account ID")
    return "account_data_" + account_id


def database(account_id: str):
    return workspace_database(engine, _schema(account_id))


def _create_workspace(conn, account_id: str) -> None:
    schema = _schema(account_id)
    conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    conn.execute(text("SELECT set_config('search_path', :schema, true)"), {"schema": schema})
    Base.metadata.create_all(conn, checkfirst=False)
    conn.execute(text("ALTER TABLE entity_overrides ADD COLUMN created_at timestamptz NOT NULL DEFAULT now()"))


def create(username: str, password: str) -> str:
    username = " ".join(username.split())
    login_key = _login_key(username)
    if not username or "\x00" in username or len(username) > 60 or login_key == _login_key(settings.admin_username):
        raise ValueError("Введите свободный логин длиной до 60 символов")
    if not 12 <= len(password) <= 256:
        raise ValueError("Пароль должен содержать от 12 до 256 символов")
    account_id = secrets.token_hex(16)
    salt = secrets.token_bytes(16)
    password_hash = salt.hex() + ":" + _digest(password, salt).hex()
    try:
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO public.accounts (id, username, login_key, password_hash) "
                              "VALUES (:id, :username, :login_key, :password_hash)"),
                         {"id": account_id, "username": username, "login_key": login_key, "password_hash": password_hash})
            _create_workspace(conn, account_id)
    except IntegrityError as exc:
        raise ValueError("Этот логин уже используется") from exc
    return account_id


def authenticate(username: str, password: str):
    if "\x00" in username or len(username) > 60 or len(password) > 256:
        return None
    with engine.begin() as conn:
        row = conn.execute(text("SELECT id, username, password_hash FROM public.accounts WHERE login_key=:key"),
                           {"key": _login_key(username)}).mappings().first()
        salt, expected = (bytes.fromhex(value) for value in row["password_hash"].split(":")) if row else (bytes(16), bytes(32))
        if not hmac.compare_digest(_digest(password, salt), expected) or row is None:
            return None
        account_id = row["id"]
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:id, 1))"), {"id": account_id})
        if conn.scalar(text("SELECT to_regnamespace(:schema)"), {"schema": _schema(account_id)}) is None:
            _create_workspace(conn, account_id)
        return account_id, row["username"]


def purge(db, now=None) -> None:
    cutoff = (now or datetime.now(timezone.utc)) - RETENTION
    expired_texts = set(db.scalars(delete(TextDoc).where(TextDoc.created_at <= cutoff).returning(TextDoc.id)))
    expired_dictionaries = set(db.scalars(delete(Dictionary).where(Dictionary.created_at <= cutoff).returning(Dictionary.id)))
    for model in (Corpus, StopList, EntityAlias, Job):
        db.execute(delete(model).where(model.created_at <= cutoff))
    if expired_texts or expired_dictionaries:
        for job in db.scalars(select(Job)):
            params = job.params or {}
            if params.get("text_id") in expired_texts or params.get("dictionary_id") in expired_dictionaries:
                db.delete(job)
            elif expired_texts.intersection(params.get("text_ids") or []):
                remaining = [text_id for text_id in params["text_ids"] if text_id not in expired_texts]
                if remaining and job.status == "queued":
                    job.params = {**params, "text_ids": remaining}
                else:
                    db.delete(job)
    db.execute(delete(Place).where(Place.updated_at <= cutoff))
    db.execute(text("DELETE FROM entity_overrides WHERE created_at <= :cutoff"), {"cutoff": cutoff})
    db.commit()


def run_workspaces() -> int:
    from app.services.jobs import requeue_stale, run_pending

    with engine.connect() as conn:
        ids = list(conn.scalars(text("SELECT id FROM public.accounts ORDER BY id")))
    processed = 0
    for account_id in ids:
        with engine.begin() as lock:
            if not lock.scalar(text("SELECT pg_try_advisory_xact_lock(hashtextextended(:id, 1))"), {"id": account_id}):
                continue
            if lock.scalar(text("SELECT to_regnamespace(:schema)"), {"schema": _schema(account_id)}) is None:
                continue
            with database(account_id):
                requeue_stale()
                with SessionLocal() as db:
                    purge(db)
                processed += run_pending(limit=1)
    return processed
