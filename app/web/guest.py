"""Guest-only endpoints. No route delegates access to the main database."""
import secrets

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.models import Dictionary, Feedback, StopList, TextDoc
from app.services import guests
from app.web.deps import render

router = APIRouter(prefix="/guest")


class Material(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(default="", max_length=160)
    body: str = Field(max_length=5 * 1024 * 1024)


class Materials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    texts: list[Material] = Field(default_factory=list, max_length=5)
    dictionaries: list[Material] = Field(default_factory=list, max_length=5)
    stopwords: str = ""
    consent: bool = False


class Consent(BaseModel):
    consent: bool = False


class Review(BaseModel):
    text: str = Field(min_length=1, max_length=10000)


def csrf(request):
    expected = request.session.get("guest_csrf", "")
    supplied = request.headers.get("x-guest-csrf", "")
    if not expected or not secrets.compare_digest(expected, supplied):
        raise HTTPException(403, "Обновите страницу и повторите действие")


def sid(request):
    value = request.session.get("guest_id")
    guests.schema_name(value)
    return value


def page(request, template, **ctx):
    return render(request, template, user=None, guest_mode=True,
                  guest_csrf=request.session.get("guest_csrf", ""), **ctx)


@router.get("")
def home(request: Request):
    if not settings.guest_database_url:
        raise HTTPException(503, "Гостевой режим пока недоступен")
    request.session.setdefault("guest_csrf", secrets.token_urlsafe(32))
    return page(request, "guest_preview.html")


@router.post("/start")
def start(request: Request, body: Consent):
    csrf(request)
    if not body.consent:
        raise HTTPException(422, "Подтвердите условия временного хранения")
    current = request.session.get("guest_id")
    if current:
        try:
            with guests.access(current) as (db, _):
                return {"active": True, **guests.state(db)}
        except HTTPException as exc:
            if exc.status_code != 410:
                raise
            guests.finish(current)
    request.session["guest_id"] = guests.create()
    request.session.pop("user", None)
    return {"active": True}


@router.get("/status")
def status(request: Request):
    if not request.session.get("guest_id"):
        return {"active": False}
    # Automatic polling does not count as human activity.
    with guests.access(sid(request), touch=False) as (db, _):
        return {"active": True, **guests.state(db)}


@router.post("/activity")
def activity(request: Request):
    csrf(request)
    with guests.access(sid(request)):
        return {"ok": True}


@router.post("/materials")
def materials(request: Request, body: Materials):
    csrf(request)
    if not body.consent:
        raise HTTPException(422, "Подтвердите условия временного хранения")
    with guests.access(sid(request)) as (db, _):
        guests.add_materials(db, body)
        return {"active": True, **guests.state(db)}


@router.delete("/materials/{kind}/{item_id}")
def remove(request: Request, kind: str, item_id: int):
    csrf(request)
    if kind not in ("texts", "dictionaries"):
        raise HTTPException(404)
    with guests.access(sid(request)) as (db, _):
        guests.remove_material(db, kind, item_id)
        return {"active": True, **guests.state(db)}


@router.post("/end")
def end(request: Request):
    csrf(request)
    if request.session.get("guest_id"):
        guests.finish(sid(request))
    request.session.pop("guest_id", None)
    return {"ok": True}


@router.post("/feedback")
def feedback(request: Request, body: Review):
    csrf(request)
    if not body.text.strip() or "\x00" in body.text:
        raise HTTPException(422, "Напишите текст отзыва")
    # Verify guest access, then deliberately leave the temporary database context.
    with guests.access(sid(request)):
        pass
    with SessionLocal() as db:
        db.add(Feedback(author="Гость", text=body.text.strip(), kind="other", page="/guest"))
        db.commit()
    return {"ok": True}


def selection(db, request):
    from app.services.selection import from_params
    params = request.query_params
    stop = db.scalar(select(StopList.id))
    if "stop" not in params and stop:
        params = params.__class__(list(params.multi_items()) + [("stop", str(stop))])
    sel = from_params(db, params)
    dictionaries = list(db.scalars(select(Dictionary).order_by(Dictionary.id)))
    raw = params.get("dictionary_id")
    dict_id = int(raw) if raw and raw.isdigit() else (dictionaries[0].id if dictionaries else None)
    if dict_id and dict_id not in {d.id for d in dictionaries}:
        raise HTTPException(404, "Словарь не найден")
    return sel, dictionaries, dict_id


@router.get("/overview")
def overview(request: Request):
    from app.services import analytics
    with guests.access(sid(request)) as (db, _):
        sel, dictionaries, dict_id = selection(db, request)
        texts = list(db.scalars(select(TextDoc).order_by(TextDoc.id)))
        freq = analytics.frequency(db, dict_id, sel.ids) if dict_id else None
        return page(request, "guest_overview.html", texts=texts, dictionaries=dictionaries,
                    dict_id=dict_id, freq=freq, busy=guests.has_jobs(db), selq=sel.query(False))


@router.get("/dashboard")
def dashboard(request: Request):
    from app.services.dashboard_v2 import build_v2
    with guests.access(sid(request)) as (db, _):
        sel, dictionaries, dict_id = selection(db, request)
        return page(request, "guest_dashboard.html", dash=build_v2(db, sel, dict_id),
                    dictionaries=dictionaries, dict_id=dict_id, sel_pairs=sel.pairs(False),
                    standalone=True, busy=guests.has_jobs(db))


@router.get("/texts/{text_id}/stats")
def stats(request: Request, text_id: int, stop: str | None = None):
    from app.services.stopwords import options, resolve
    from app.services.textstats import FEATURE_VALUE_LABELS, frequency_lists, get_stats
    with guests.access(sid(request)) as (db, _):
        doc = db.get(TextDoc, text_id)
        if not doc:
            raise HTTPException(404, "Текст не найден")
        stop = stop if stop is not None else str(db.scalar(select(StopList.id)) or "")
        st = get_stats(db, text_id)
        if st and stop:
            st = {**st, "frequency": frequency_lists(st, resolve(db, stop))}
        return page(request, "text_stats.html", doc=doc, st=st, stop=stop,
                    stop_options=options(db), FEATURE_VALUE_LABELS=FEATURE_VALUE_LABELS)
