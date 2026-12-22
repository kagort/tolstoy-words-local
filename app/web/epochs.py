"""Настройки эпохи хранятся в схеме текущей рабочей области."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import delete, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db import get_session
from app.models import Corpus, EpochPin, TextDoc
from app.services import manual_rules
from app.services.selection import from_params
from app.web.custom_maps import check_write

router = APIRouter(prefix="/api/epochs", dependencies=[Depends(check_write)])
# Последний шаг — современная подложка Natural Earth.
YEARS = (-2000, -1000, -500, -1, 500, 1000, 1200, 1500, 1600, 1700, 1800, 1815,
         1871, 1900, 1914, 1920, 1938, 1945, 1960, 1994, 2012, 2026)


def nearest(year):
    def ordinal(y):
        return y + (y < 0)  # между 1 до н. э. и 1 н. э. один год

    return min(YEARS, key=lambda y: abs(ordinal(y) - ordinal(year)))


def targets(db, sel):
    if db.info.get("guest_workspace") and not db.scalar(text("SELECT to_regclass('epoch_pins')")):
        # Гостевые схемы, открытые до обновления, не проходят Alembic.
        EpochPin.__table__.create(db.connection(), checkfirst=True)
        db.commit()
    result = {}
    if len(sel.texts) == 1:
        doc = db.get(TextDoc, sel.texts[0])
        if doc:
            result["text"] = (EpochPin.text_id, doc.id, doc.title)
    if sel.corpus_id and (sel.corpus_ids or not manual_rules.personal(db)) and (corpus := db.get(Corpus, sel.corpus_id)):
        result["corpus"] = (EpochPin.corpus_id, corpus.id, corpus.name)
    return result


def context(db, sel):
    pins = {}
    for scope, (column, key, title) in targets(db, sel).items():
        if manual_rules.personal(db):
            value = manual_rules.pin(db, sel, "epoch", scope) or {}
            pins[scope] = dict(title=title, year=value.get("year"), layer=value.get("layer"))
            continue
        pin = db.scalar(select(EpochPin).where(column == key))
        pins[scope] = dict(title=title, year=pin.year if pin else None, layer=pin.layer if pin else None)
    return dict(years=YEARS, pins=pins, query=sel.query(False))


@router.post("")
def update(request: Request, scope: Literal["text", "corpus"], year: int | None = None,
           db: Session = Depends(get_session)):
    sel = from_params(db, request.query_params)
    target = targets(db, sel).get(scope)
    if not target:
        raise HTTPException(400, "Выберите один текст или корпус")
    column, key, _ = target
    if manual_rules.personal(db):
        if year is not None and (not year or not YEARS[0] <= year <= YEARS[-1]):
            raise HTTPException(422, "Укажите год в пределах шкалы, кроме нуля")
        level = str(key) if scope == "text" else f"corpus:{key}"
        value = dict(year=year, layer=nearest(year)) if year else None
        manual_rules.save(db, level, "epoch", {"": value})
    elif year is None:
        db.execute(delete(EpochPin).where(column == key))
    else:
        if not year or not YEARS[0] <= year <= YEARS[-1]:
            raise HTTPException(422, "Укажите год в пределах шкалы, кроме нуля")
        values = dict(year=year, layer=nearest(year))
        stmt = insert(EpochPin).values({column: key, **values})
        db.execute(stmt.on_conflict_do_update(index_elements=[column], set_=values))
    db.commit()
    return context(db, sel)
