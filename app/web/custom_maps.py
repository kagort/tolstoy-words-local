"""Ручная разметка карт. AuthMiddleware выбирает схему для каждого запроса /api/."""
import secrets
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db import get_session
from app.models import Corpus, CustomMap, MapPin
from app.nlp.tree import norm
from app.services import custom_maps, entities, manual_rules
from app.services.selection import from_params

KINDS = {"city": "Город, поселение", "country": "Страна", "region": "Область", "water": "Водоём, река",
         "forest": "Лес", "mountain": "Гора", "building": "Здание", "station": "Станция", "other": "Другое"}
MAX_SIZE = 8 * 1024 * 1024


def check_write(request: Request):
    if request.method != "GET" and request.headers.get("X-Map-Edit") != "1":
        raise HTTPException(403, "Откройте карту в приложении")


router = APIRouter(prefix="/api/custom-maps", dependencies=[Depends(check_write)])


def get_map(db, key, revision=None):
    stmt = select(CustomMap).where(CustomMap.id == key)
    item = db.scalar(stmt.with_for_update() if revision is not None else stmt)
    if item is None:
        raise HTTPException(404, "Карта недоступна")
    if revision is not None and item.revision != revision:
        raise HTTPException(409, "Карта изменилась. Обновите страницу.")
    return item


def context(db, sel, requested, pinned):
    maps = db.execute(select(CustomMap.id, CustomMap.title).order_by(CustomMap.updated_at.desc())).all()
    key = requested or pinned.get("text") or pinned.get("corpus")
    current = next((m for m in maps if m.id == key), maps[0] if maps else None)
    names = entities.entity_index(db, sel.ids, etype="LOC", top=None)
    return dict(custom_maps=maps, current_map=current, pins=pinned, map_kinds=KINDS,
                locations=[{"name": row["name"], "count": row["count"]} for row in names["items"]])


@router.post("")
def upload(title: str = Form(..., max_length=120), image: UploadFile = File(...), db: Session = Depends(get_session)):
    data = image.file.read(MAX_SIZE + 1)
    if not title.strip() or "\0" in title:
        raise HTTPException(400, "Укажите название карты")
    if len(data) > MAX_SIZE:
        raise HTTPException(413, "Выберите изображение до 8 МБ")
    if data.startswith(b"\x89PNG\r\n\x1a\n") and data[12:16] == b"IHDR":
        mime = "image/png"
    elif data.startswith(b"\xff\xd8\xff") and b"\xff\xd9" in data[-1024:]:
        mime = "image/jpeg"
    else:
        raise HTTPException(400, "Выберите изображение JPEG или PNG")
    db.execute(text("LOCK TABLE custom_maps IN SHARE ROW EXCLUSIVE MODE"))
    if db.info.get("guest_workspace") and db.scalar(select(func.count()).select_from(CustomMap)) >= 3:
        raise HTTPException(409, "В гостевой сессии доступно три карты. Удалите одну перед загрузкой.")
    item = CustomMap(id=secrets.token_hex(16), title=title.strip(), image=data, mime=mime)
    db.add(item)
    if manual_rules.personal(db):
        db.flush()
        try:
            manual_rules.save(db, "all", "image", {item.id: {}}, map_id=item.id)
        except ValueError as exc:
            raise HTTPException(400, "Сначала загрузите текст") from exc
    db.commit()
    return {"id": item.id}


@router.get("/{key}/image")
def picture(key: str, db: Session = Depends(get_session)):
    item = get_map(db, key)
    return Response(item.image, media_type=item.mime, headers={
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox", "Cross-Origin-Resource-Policy": "same-origin",
    })


@router.delete("/{key}")
def remove(key: str, revision: int, db: Session = Depends(get_session)):
    db.delete(get_map(db, key, revision))
    db.commit()
    return {"deleted": True}


@router.post("/{key}/pin")
def pin(key: str, request: Request, scope: Literal["text", "corpus"], enabled: bool, db: Session = Depends(get_session)):
    sel = from_params(db, request.query_params)
    get_map(db, key)
    if scope == "text" and len(sel.texts) == 1:
        column, target = MapPin.text_id, sel.texts[0]
    elif (scope == "corpus" and sel.corpus_id and db.get(Corpus, sel.corpus_id)
          and (sel.corpus_ids or not manual_rules.personal(db))):
        column, target = MapPin.corpus_id, sel.corpus_id
    else:
        raise HTTPException(400, "Выберите один текст или корпус")
    if manual_rules.personal(db):
        level = str(target) if scope == "text" else f"corpus:{target}"
        manual_rules.save(db, level, "map", {"": {"map_id": key} if enabled else None}, map_id=key)
    elif enabled:
        stmt = insert(MapPin).values({column: target, MapPin.map_id: key})
        db.execute(stmt.on_conflict_do_update(index_elements=[column], set_={"map_id": key}))
    else:
        db.execute(delete(MapPin).where(column == target, MapPin.map_id == key))
    db.commit()
    return custom_maps.pins(db, sel)


class Point(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, allow_inf_nan=False, extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    kind: str
    entity: str = Field(default="", max_length=500)
    variants: list[str] = Field(default_factory=list, max_length=20)
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)


@router.get("/{key}/points")
def points(key: str, request: Request, db: Session = Depends(get_session)):
    item = get_map(db, key)
    ids = from_params(db, request.query_params).ids
    hits = custom_maps.occurrences(db, ids, item.points)
    return {"revision": item.revision, "points": [
        dict(p, count=sum(map(len, hits[p["id"]].values()))) for p in item.points
    ]}


@router.put("/{key}/points/{pid}")
def save_point(key: str, pid: str, revision: int, point: Point, db: Session = Depends(get_session)):
    item = get_map(db, key, revision)
    if point.kind not in KINDS or any(not v or len(v) > 200 for v in point.variants):
        raise HTTPException(400, "Проверьте тип и варианты названия")
    if any("\0" in value for value in (point.name, point.entity, *point.variants)):
        raise HTTPException(400, "Недопустимый символ в названии")
    if pid == "new":
        pid = secrets.token_hex(12)
    elif not any(p["id"] == pid for p in item.points):
        raise HTTPException(404, "Отметка удалена")
    rest = [p for p in item.points if p["id"] != pid]
    if any(norm(p["name"]) == norm(point.name) or (point.entity and p["entity"] == point.entity) for p in rest):
        raise HTTPException(409, "Место уже отмечено. Выберите его в списке.")
    item.points = [*rest, dict(point.model_dump(), id=pid)]
    item.revision += 1
    db.commit()
    return {"id": pid}


@router.delete("/{key}/points/{pid}")
def remove_point(key: str, pid: str, revision: int, db: Session = Depends(get_session)):
    item = get_map(db, key, revision)
    item.points = [p for p in item.points if p["id"] != pid]
    item.revision += 1
    db.commit()
    return {"deleted": True}


@router.get("/{key}/points/{pid}/mentions")
def mentions(key: str, pid: str, request: Request, db: Session = Depends(get_session)):
    item = get_map(db, key)
    for point in item.points:
        if point["id"] == pid:
            return custom_maps.place_contexts(db, from_params(db, request.query_params).ids, point)
    raise HTTPException(404, "Отметка удалена")
