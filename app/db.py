"""Подключение к PostgreSQL (SQLAlchemy 2)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings


class Base(DeclarativeBase):
    pass


def _connect_args() -> dict:
    """Даты из базы приходят в часовом поясе TIMEZONE (по умолчанию в контейнере PostgreSQL — UTC)."""
    tz = (settings.timezone or "").strip()
    if not tz or not all(c.isalnum() or c in "/_+-" for c in tz):
        return {}
    return {"options": f"-c timezone={tz}"}


engine = create_engine(settings.sqlalchemy_url, pool_pre_ping=True, future=True, connect_args=_connect_args())
GUEST_DATABASE: ContextVar[tuple | None] = ContextVar("guest_database", default=None)


class RoutedSessionMaker(sessionmaker):
    def __call__(self, **kwargs):
        scope = GUEST_DATABASE.get()
        if scope is not None:
            guest_engine, schema = scope
            kwargs["bind"] = guest_engine
            kwargs["info"] = {**kwargs.get("info", {}), "guest_schema": schema}
        return super().__call__(**kwargs)


@event.listens_for(Session, "after_begin")
def _guest_search_path(session, transaction, connection):
    schema = session.info.get("guest_schema")
    if schema:
        # Transaction-local: pooled connections cannot retain another guest's path.
        # No public fallback: raw COPY/sequence queries use the same isolated schema.
        connection.execute(text("SELECT set_config('search_path', :schema, true)"), {"schema": schema})


SessionLocal = RoutedSessionMaker(bind=engine, expire_on_commit=False, class_=Session)


def get_session() -> Iterator[Session]:
    """Зависимость FastAPI: одна сессия на запрос."""
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@contextmanager
def session_scope() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
