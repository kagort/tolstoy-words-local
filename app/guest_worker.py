"""Dedicated worker and expiry sweeper; never reads the main work queue."""
import logging
import threading
import time

from sqlalchemy import text

from app.services import guests

log = logging.getLogger(__name__)


def run_one(sid):
    from app.services.jobs import requeue_stale, run_pending

    with guests.shared_lock(sid) as conn:
        acquired = conn.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": -guests.lock_key(sid)})
        conn.commit()
        if not acquired:
            return 0
        try:
            row = conn.execute(text("SELECT closing FROM public.guest_sessions WHERE id=:sid"), {"sid": sid}).first()
            conn.commit()
            if not row or row.closing:
                return 0
            with guests.database(sid):
                requeue_stale()
                done = run_pending(limit=1)
            if done:
                conn.execute(text("UPDATE public.guest_sessions SET last_activity=now() WHERE id=:sid"), {"sid": sid})
                conn.commit()
            return done
        finally:
            conn.rollback()
            conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": -guests.lock_key(sid)})
            conn.commit()


def sweep():
    while True:
        try:
            guests.cleanup()
        except Exception:
            log.exception("Guest cleanup failed")
        time.sleep(10)


def main():
    logging.basicConfig(level=logging.INFO)
    guests.initialize()
    threading.Thread(target=sweep, daemon=True).start()
    while True:
        done = 0
        try:
            for sid in guests.session_ids():
                done += run_one(sid)
        except Exception:
            log.exception("Guest worker iteration failed")
        if not done:
            time.sleep(1)


if __name__ == "__main__":
    main()
