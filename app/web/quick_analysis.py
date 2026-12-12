import secrets
from urllib.parse import urlencode

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.models import Dictionary
from app.services import guests
from app.services.dictionaries import create_dictionary
from app.services.ingest import create_text
from app.web.deps import render

router = APIRouter()


def form(request, *, title="", body="", dictionary="", error=None, status=200, guest_limit=""):
    is_guest = not request.session.get("user")
    response = render(
        request, "quick_analysis.html", pasted_title=title, body=body, dictionary=dictionary,
        error=error, guest_limit=guest_limit, is_guest=is_guest, guest_available=bool(settings.guest_database_url),
        text_limit=guests.TEXT_LIMIT,
        quick_csrf=request.session.setdefault("quick_csrf", secrets.token_urlsafe(32)),
    )
    response.status_code = status
    return response


@router.get("/analysis/quick")
def quick_form(request: Request):
    return form(request)


def save(db, title, body, entries):
    doc = create_text(db, filename="quick-analysis.txt", title=title.strip() or "Быстрый анализ",
                      data=body.encode("utf-8"))
    dictionary = None
    if entries:
        base = f"Быстрый анализ · текст {doc.id}"
        name, suffix = base, 1
        while db.scalar(select(Dictionary.id).where(Dictionary.name == name)):
            suffix += 1
            name = f"{base} ({suffix})"
        dictionary = create_dictionary(db, name, [{"surface": word} for word in entries],
                                       settings={"no_categories": True}, enqueue_match=False)
    db.commit()
    return doc.id, dictionary.id if dictionary else None


@router.post("/analysis/quick")
def quick_submit(request: Request, body: str = Form(...), dictionary: str = Form(""),
                 title: str = Form(""), token: str = Form(""), consent: bool = Form(False)):
    expected = request.session.get("quick_csrf", "")
    if not expected or not secrets.compare_digest(expected.encode(), token.encode()):
        raise HTTPException(403, "Обновите страницу и повторите действие")
    is_guest = not request.session.get("user")
    try:
        if len(title) > 160:
            raise HTTPException(422, "Название текста должно быть не длиннее 160 символов")
        count = guests.validate_text(body, title, guests.TEXT_LIMIT)
        entries = guests.dictionary_words(dictionary) if dictionary.strip() else []
        if is_guest:
            if not consent:
                raise HTTPException(422, "Подтвердите условия временного хранения")
            current = request.session.get("guest_id")
            if current:
                try:
                    with guests.access(current) as (db, _):
                        guests.check_material_capacity(db, [count], int(bool(entries)))
                        text_id, dictionary_id = save(db, title, body, entries)
                except HTTPException as exc:
                    if exc.status_code != 410:
                        raise
                    request.session.pop("guest_id", None)
            if not request.session.get("guest_id"):
                current = guests.create()
                request.session["guest_id"] = current
                with guests.access(current) as (db, _):
                    text_id, dictionary_id = save(db, title, body, entries)
            request.session.setdefault("guest_csrf", secrets.token_urlsafe(32))
        else:
            with SessionLocal() as db:
                text_id, dictionary_id = save(db, title, body, entries)
    except HTTPException as exc:
        return form(request, title=title, body=body, dictionary=dictionary, error=exc.detail, status=exc.status_code,
                    guest_limit=exc.detail if is_guest and isinstance(exc, guests.MaterialLimit) else "")
    query = {"quick": 1}
    if dictionary_id:
        query["dictionary_id"] = dictionary_id
    return RedirectResponse(f"/texts/{text_id}/stats?{urlencode(query)}", status_code=303)
