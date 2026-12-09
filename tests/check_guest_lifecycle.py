"""Storage/lifecycle checks: run ONLY inside quotverba-guest-test web.

python -c "exec(open('/app/tests/check_guest_lifecycle.py').read())"
Uses dedicated guest storage and temporary schemas; does not migrate/drop main tables.
"""
import time
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import func, select, text

from app.config import settings
from app.db import SessionLocal
from app.models import Feedback, Job, TextDoc
from app.services import guests

assert "@guest-db:5432/guest_temp" in settings.guest_database_url, "Isolated test guest DB required"
assert "@db:5432/guest_preview" in settings.database_url, "Isolated test persistent DB required"


def age(sid):
    with guests.guest_engine().begin() as conn:
        conn.execute(text("UPDATE public.guest_sessions SET last_activity=now()-interval '31 minutes' WHERE id=:sid"), {"sid": sid})


def exists(sid):
    with guests.guest_engine().connect() as conn:
        return bool(conn.scalar(text("SELECT count(*) FROM pg_namespace WHERE nspname=:schema"), {"schema": guests.schema_name(sid)}))


def gone(sid):
    deadline = time.monotonic() + 15
    while exists(sid) and time.monotonic() < deadline:
        time.sleep(.2)
    assert not exists(sid), "Background sweeper must remove schema"


def main():
    sessions = []
    with SessionLocal() as db:
        main_text_count = db.scalar(select(func.count()).select_from(TextDoc))
    try:
        idle = guests.create(); sessions.append(idle)
        with guests.access(idle) as (db, _):
            db.add(TextDoc(title="Temporary", raw_text="Временный гостевой текст", status="ready"))
            db.commit()
        age(idle)
        try:
            with guests.access(idle):
                raise AssertionError("Expired session accepted")
        except HTTPException as exc:
            assert exc.status_code == 410
        gone(idle)
        print("Expired data and entire schema removed by background sweeper: OK", flush=True)

        busy = guests.create(); sessions.append(busy)
        with guests.access(busy) as (db, _):
            job = Job(kind="ingest", title="Lifecycle test", status="running", params={}, heartbeat_at=guests.now())
            db.add(job); db.commit()
        age(busy)
        with guests.access(busy, touch=False) as (db, _):
            assert guests.has_jobs(db)
        assert not guests.cleanup_one(busy), "Analysis must protect an otherwise expired session"
        # Model an in-flight worker: it holds a shared lock across the whole job.
        with guests.shared_lock(busy):
            guests.finish(busy)
            assert exists(busy), "Do not drop schema under an active worker"
            with guests.database(busy), SessionLocal() as db:
                assert db.scalar(select(Job.cancel_requested))
            try:
                with guests.access(busy):
                    raise AssertionError("Closing session still accessible")
            except HTTPException as exc:
                assert exc.status_code == 410
        gone(busy)
        print("Active analysis protects session; end closes access, requests cancellation and defers physical cleanup: OK", flush=True)

        # Transaction-scoped routing survives rollback and does not leak into normal sessions.
        a = guests.create(); b = guests.create(); sessions.extend([a, b])
        with guests.database(a), SessionLocal() as db:
            db.add(TextDoc(title="Guest A", raw_text="Первый", status="ready")); db.commit()
            assert db.scalar(text("SELECT current_schema()")) == guests.schema_name(a)
            db.rollback()
            assert db.scalar(text("SELECT current_schema()")) == guests.schema_name(a)
        with guests.database(b), SessionLocal() as db:
            assert not db.scalar(select(TextDoc.id))
            assert db.scalar(text("SELECT current_schema()")) == guests.schema_name(b)
        with SessionLocal() as db:
            assert db.scalar(select(func.count()).select_from(TextDoc)) == main_text_count
            assert db.scalar(text("SELECT current_schema()")) == "public"
            # Submitted by the HTTP test and still present after guest schema deletion.
            review = db.scalar(select(Feedback).where(Feedback.text == "GUEST-001 integration check: dashboard and limits"))
            assert review is not None and review.author == "Гость" and review.page == "/guest"
        print("Schema routing/rollback, persistent DB unchanged, feedback survives guest deletion: OK", flush=True)
    finally:
        for sid in sessions:
            guests.finish(sid)


if __name__ == "__main__":
    main()
