"""Guest-only endpoints. No route delegates access to the main database."""
import secrets
from urllib.parse import urlencode

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.config import settings
from app.models import Dictionary, DictionaryEntry, StopList, TextDoc
from app.services import guests
from app.web import pages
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
    stopwords: str | None = None
    consent: bool = False


class Consent(BaseModel):
    consent: bool = False


def csrf(request, token=None):
    expected = request.session.get("guest_csrf", "")
    supplied = request.headers.get("x-guest-csrf", "") if token is None else token
    if not expected or not secrets.compare_digest(expected.encode(), supplied.encode()):
        raise HTTPException(403, "Обновите страницу и повторите действие")


def prepare_csrf(request):
    return request.session.setdefault("guest_csrf", secrets.token_urlsafe(32))


def sid(request):
    value = request.session.get("guest_id")
    guests.schema_name(value)
    return value


def page(request, template, **ctx):
    return render(request, template, user=None, guest_mode=True,
                  guest_csrf=request.session.get("guest_csrf", ""), **ctx)


@router.get("")
def home(request: Request):
    return pages.redirect("/" if request.session.get("guest_id") or request.session.get("user") else "/login")


@router.get("/legacy-form")
def legacy_form(request: Request):
    if not settings.guest_database_url:
        raise HTTPException(503, "Гостевой режим пока недоступен")
    prepare_csrf(request)
    return page(request, "guest_preview.html")


@router.post("/start")
def start(request: Request, body: Consent):
    csrf(request)
    if not body.consent:
        raise HTTPException(422, "Подтвердите условия временного хранения")
    return start_session(request)


def start_session(request):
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
    request.session.pop("account_id", None)
    return {"active": True}


@router.post("/enter")
def enter(request: Request, token: str = Form("")):
    csrf(request, token)
    start_session(request)
    response = pages.redirect("/")
    response.delete_cookie("qv_sel")
    return response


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


@router.get("/alive")
def alive(request: Request):
    with guests.lease(sid(request), touch=False):
        return {"active": True}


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


def selection(db, request):
    from app.services.selection import from_params
    params = request.query_params
    stop = guests.material_stop_list(db)
    if "stop" not in params and stop:
        params = params.__class__(list(params.multi_items()) + [("stop", str(stop.id))])
    sel = from_params(db, params)
    dictionaries = list(db.scalars(select(Dictionary).order_by(Dictionary.id)))
    raw = params.get("dictionary_id")
    dict_id = pages._int(raw) if raw is not None else (dictionaries[0].id if dictionaries else None)
    if dict_id and dict_id not in {d.id for d in dictionaries}:
        raise HTTPException(404, "Словарь не найден")
    return sel, dictionaries, dict_id


@router.get("/stopwords")
def stopwords(request: Request):
    from app.services.stopwords import BUILTIN_NAME, builtin_words

    with guests.access(sid(request)) as (db, _):
        lists = list(db.scalars(select(StopList).order_by(StopList.name)))
        return page(request, "stopwords.html", lists=lists, builtin=builtin_words(), builtin_name=BUILTIN_NAME)


@router.get("/stopwords/builtin.txt")
def stopwords_builtin(request: Request):
    with guests.access(sid(request)):
        return pages.stopwords_builtin_txt()


@router.post("/stopwords")
def stopwords_create(request: Request, name: str = Form(...), description: str = Form(""),
                     words: str = Form(""), file: UploadFile | None = File(None),
                     with_builtin: str | None = Form(None), token: str = Form("")):
    csrf(request, token)
    with guests.access(sid(request)) as (db, _):
        return pages.stopwords_create(request, name, description, words, file, with_builtin, db)


@router.post("/stopwords/{list_id}")
def stopwords_update(request: Request, list_id: int, name: str = Form(...), description: str = Form(""),
                     words: str = Form(""), token: str = Form("")):
    csrf(request, token)
    with guests.access(sid(request)) as (db, _):
        return pages.stopwords_update(request, list_id, name, description, words, db)


@router.post("/stopwords/{list_id}/delete")
def stopwords_delete(request: Request, list_id: int, token: str = Form("")):
    csrf(request, token)
    with guests.access(sid(request)) as (db, _):
        return pages.stopwords_delete(request, list_id, db)


@router.get("/overview")
def overview(request: Request):
    from app.services import analytics
    with guests.access(sid(request)) as (db, _):
        sel, dictionaries, dict_id = selection(db, request)
        texts = list(db.scalars(select(TextDoc).order_by(TextDoc.id)))
        freq = analytics.frequency(db, dict_id, sel.ids) if dict_id else None
        return page(request, "guest_overview.html", texts=texts, dictionaries=dictionaries,
                    dict_id=dict_id, freq=freq, busy=guests.has_jobs(db), sel=sel,
                    stop_options=pages.stop_options(db))


@router.get("/dashboard")
def dashboard(request: Request):
    from app.services.dashboard_v2 import build_v2
    with guests.access(sid(request)) as (db, _):
        sel, dictionaries, dict_id = selection(db, request)
        return page(request, "guest_dashboard.html", dash=build_v2(db, sel, dict_id),
                    dictionaries=dictionaries, dict_id=dict_id, sel_pairs=sel.pairs(False), sel=sel,
                    stop_options=pages.stop_options(db),
                    standalone=True, busy=guests.has_jobs(db))


@router.get("/analysis")
def analysis(request: Request):
    from app.services import analytics as A
    from app.services.geo import KIND_LABELS, place_map
    from app.web.deps import conc_filters

    qp = request.query_params
    tab = qp.get("tab", "entities")
    if tab not in ("entities", "geo", "profile", "conc"):
        raise HTTPException(404)
    with guests.access(sid(request)) as (db, _):
        sel, dictionaries, dict_id = selection(db, request)
        texts = list(db.scalars(select(TextDoc).where(TextDoc.status == "ready").order_by(TextDoc.id)))
        ctx = dict(tab=tab, sel=sel, dictionaries=dictionaries, dict_id=dict_id, texts=texts,
                   stop_options=pages.stop_options(db), busy=guests.has_jobs(db))
        if tab == "entities":
            ctx.update(pages._entities_context(db, request, dict_id, sel))
        elif tab == "geo":
            ctx.update(geo=place_map(db, sel.ids), GEO_KINDS=KIND_LABELS,
                       geo_mode="countries" if qp.get("geo_mode") == "countries" else "places")
        else:
            entries = list(db.scalars(select(DictionaryEntry).where(DictionaryEntry.dictionary_id == dict_id)
                                      .order_by(DictionaryEntry.surface))) if dict_id else []
            entry_id = pages._int(qp.get("entry_id"))
            if entry_id not in {entry.id for entry in entries}:
                entry_id = entries[0].id if entries else None
            counts = {row["entry_id"]: row["count"] for row in A.frequency(db, dict_id, sel.ids)["rows"]} if entries else {}
            ctx.update(entries=entries, entry_id=entry_id, word_counts=counts, PROFILE_TOP=25, n_texts=len(sel.ids),
                       sq=sel.query(False) + f"&dictionary_id={dict_id or ''}", profile=None)
            if entry_id and tab == "profile":
                scopes = ("direct", "shared", "uncertain") if qp.get("uncertain") else ("direct", "shared")
                ctx.update(profile=A.word_profile(db, entry_id, sel.ids, scopes=scopes, stop=sel.stopset,
                                                  include_negated=bool(qp.get("negated")), top=10000),
                           forms=A.forms_distribution(db, entry_id, sel.ids))
            if entry_id and tab == "conc":
                filters = conc_filters(qp, entry_id, None)
                ctx["conc"] = A.concordance(db, dict_id, sel.ids, page=max(1, pages._int(qp.get("page")) or 1), **filters)
        return page(request, "guest_analysis.html", **ctx)


@router.get("/api/entities/mentions")
def entity_mentions(request: Request):
    with guests.access(sid(request)) as (db, _):
        return pages.entity_mentions(request, db)


@router.post("/analysis/profile")
def find_profile_word(request: Request, word: str = Form(...), token: str = Form("")):
    from app.services.dictionaries import add_entries, create_dictionary, entry_key, make_entry
    from app.web.deps import flash

    csrf(request, token)
    target = "/guest/analysis?tab=profile"
    try:
        words = guests.dictionary_words(word)
        if len(guests.words(word)) != 1:
            raise HTTPException(422, "Введите одно слово")
        surface = words[0]
        with guests.access(sid(request)) as (db, _):
            dictionaries = list(db.scalars(select(Dictionary)))
            dictionary = next((d for d in dictionaries if (d.settings or {}).get("guest_profile")), None)
            if dictionary is None:
                guests.check_material_capacity(db, [], 1)
                name = "Слова для портрета"
                names = {d.name for d in dictionaries}
                suffix = 1
                while name in names:
                    suffix += 1
                    name = f"Слова для портрета ({suffix})"
                dictionary = create_dictionary(db, name, [{"surface": surface}],
                                               settings={"no_categories": True, "guest_profile": True})
                entry = dictionary.entries[0]
            else:
                key = entry_key(make_entry({"surface": surface}))
                entry = next((entry for entry in dictionary.entries if entry_key(entry) == key), None)
                if entry is None:
                    guests.check_material_capacity(db, [], 0)
                    if len(dictionary.entries) >= guests.DICTIONARY_LIMIT:
                        raise guests.MaterialLimit("В словаре для портретов уже 20 слов")
                    entry = add_entries(db, dictionary, [{"surface": surface}])[0]
            db.commit()
            return pages.redirect(f"{target}&" + urlencode({"dictionary_id": dictionary.id, "entry_id": entry.id, "pending": 1}))
    except HTTPException as exc:
        if exc.status_code not in (409, 422):
            raise
        if isinstance(exc, guests.MaterialLimit):
            request.session["guest_limit"] = exc.detail
        flash(request, exc.detail, "error")
        return pages.redirect(target)


@router.get("/analysis/entities-index")
def entity_index(request: Request):
    with guests.access(sid(request)) as (db, _):
        sel, _, dict_id = selection(db, request)
        ctx = pages._entities_context(db, request, dict_id, sel, full=False)
        return page(request, "_entities_index.html", sel=sel, **ctx)


@router.get("/api/entities/cooccurrence")
def entity_cooccurrence(request: Request):
    with guests.access(sid(request)) as (db, _):
        return pages.entity_cooccurrence(request, db)


@router.get("/texts/{text_id}/stats")
def stats(request: Request, text_id: int, stop: str | None = None, noprop: bool = False):
    from app.services.entities import name_lemmas
    from app.services.stopwords import options, resolve
    from app.services.textstats import FEATURE_VALUE_LABELS, frequency_lists, get_stats
    with guests.access(sid(request)) as (db, _):
        doc = db.get(TextDoc, text_id)
        if not doc:
            raise HTTPException(404, "Текст не найден")
        default = guests.material_stop_list(db)
        stop = stop if stop is not None else str(default.id if default else "")
        st = get_stats(db, text_id, noprop=noprop)
        if st and (stop or noprop):
            names = name_lemmas(db, [text_id]) if noprop else frozenset()
            st = {**st, "frequency": frequency_lists(st, resolve(db, stop) | names, noprop=noprop)}
        return page(request, "text_stats.html", doc=doc, st=st, stop=stop, noprop=noprop,
                    stop_options=options(db), FEATURE_VALUE_LABELS=FEATURE_VALUE_LABELS)
