"""Export and review personal settings archives."""
from datetime import date

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.exc import DataError, IntegrityError
from starlette.background import BackgroundTask

from app.db import get_session
from app.models import Corpus, Dictionary, TextDoc
from app.services import archive_import, archive_review, settings_archive
from app.services.quicksearch import is_quick
from app.web.deps import flash, render


def signed_in(request: Request):
    if not request.session.get("user") or getattr(request.state, "workspace_guest", False):
        raise HTTPException(403, "Войдите в учётную запись")


router = APIRouter(prefix="/settings-archive", dependencies=[Depends(signed_in)])


@router.get("")
def page(request: Request, db=Depends(get_session)):
    texts = db.execute(select(TextDoc.id, TextDoc.title).where(TextDoc.status != "deleting").order_by(TextDoc.title))
    corpora = db.execute(select(Corpus.id, Corpus.name).where(Corpus.texts.any()).order_by(Corpus.name))
    dictionaries = [d for d in db.scalars(select(Dictionary).order_by(Dictionary.name)) if not is_quick(d)]
    return render(request, "settings_archive.html", texts=texts.all(), corpora=corpora.all(), dictionaries=dictionaries)


@router.post("/download")
def download(request: Request, target: str = Form(..., max_length=24), dictionaries: list[int] = Form([]),
             maps: bool = Form(False), mentions: bool = Form(False), db=Depends(get_session)):
    try:
        file = settings_archive.export(db, target, dictionaries, maps, mentions)
    except (ValueError, DataError) as exc:
        flash(request, str(exc) if isinstance(exc, ValueError) else "Проверьте выбранную область", "error")
        return RedirectResponse("/settings-archive", 303)
    return StreamingResponse(iter(lambda: file.read(128 * 1024), b""), media_type="application/zip",
                             headers={"Content-Disposition": f'attachment; filename="quotverba-{date.today()}.qvsettings"',
                                      "Cache-Control": "private, no-store"},
                             background=BackgroundTask(file.close))


def read_archive(file: UploadFile, *, full=False):
    if file.size is None or file.size > settings_archive.MAX_ARCHIVE:
        raise ValueError("Размер архива не должен превышать 256 МБ")
    return archive_review.read(file.file, full=full)


@router.post("/review")
def review(request: Request, archive: UploadFile = File(...), db=Depends(get_session)):
    try:
        package = read_archive(archive, full=True)
        docs = list(package.docs.values())
        groups = {ref: c.name for ref, c in package.groups.items()}
        dictionaries = package.dictionaries
    except ValueError as exc:
        return {"error": str(exc)}
    existing = set(db.scalars(select(Dictionary.name)))
    corpora = set(db.scalars(select(Corpus.name)))
    rows = []
    for d in dictionaries:
        names = [groups.get(c) for c in d.corpora]
        missing = d.scope == "corpora" and (not names or any(c not in corpora for c in names))
        rows.append(dict(name=d.name, entries=len(d.entries), copy=d.name in existing, missing=missing,
                         scope="Все тексты" if d.scope == "all" else ", ".join(c or "?" for c in names)))
    targets = [dict(id=t.id, name=t.title) for t in db.scalars(select(TextDoc).where(
        TextDoc.status == "ready").order_by(TextDoc.id))]
    available = {c.name: c.id for c in db.scalars(select(Corpus).order_by(Corpus.id))}
    sections = {"map" if kind == "image" else kind for kind, _, _ in package.rules}
    if any(d._anchors for d in docs):
        sections.add("mention")
    return dict(texts=archive_review.compare(db, docs), dictionaries=rows, targets=targets,
                corpora=[dict(id=i, name=n) for n,i in available.items()],
                groups=[dict(ref=k, name=n, default=available.get(n)) for k,n in groups.items()],
                sections=sorted(sections))


def selection(value):
    try:
        return archive_import.Selection.model_validate_json(value)
    except ValueError as exc:
        raise ValueError("Проверьте выбранные тексты, корпуса и разделы") from exc


@router.post("/plan")
def plan(archive: UploadFile = File(...), options: str = Form(...), db=Depends(get_session)):
    try:
        package = read_archive(archive, full=True)
        return archive_import.Plan(db, package, selection(options)).result()
    except ValueError as exc:
        return {"error": str(exc)}


@router.post("/restore")
def restore(request: Request, archive: UploadFile = File(...), selected: list[int] = Form([]),
            options: str = Form(""), token: str = Form(""), db=Depends(get_session)):
    saved = skipped = 0
    try:
        if options:
            package = read_archive(archive, full=True)
            groups = {k: g.name for k,g in package.groups.items()}
            dictionaries = package.dictionaries
            sel = selection(options)
            if not sel.sections:
                raise ValueError("Выберите разделы правок")
            preview = archive_import.Plan(db, package, sel, commit=True)
            saved = preview.apply(token)
            skipped = len(preview.issues) + len(preview.actions) - saved
        else:
            _, groups, dictionaries = read_archive(archive)
        names = archive_review.restore(db, groups, dictionaries, selected) if selected or not options else []
        db.commit()
    except (ValueError, DataError, IntegrityError) as exc:
        db.rollback()
        flash(request, str(exc) if isinstance(exc, ValueError) else "Не удалось сохранить словари. Проверьте архив.", "error")
        return RedirectResponse("/settings-archive", 303)
    if options:
        flash(request, f"Применено правок — {saved}. Пропущено — {skipped}. Совпадений — {preview.counts['same']}.", "success")
    if names:
        flash(request, f"Восстановлено словарей — {len(names)}. Запущен пересчёт вхождений.", "success")
    return RedirectResponse("/dictionaries" if names else "/settings-archive", 303)
