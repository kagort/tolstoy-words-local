"""Отделённые упоминания. Исходные тексты и правила слияния не меняются."""
from collections import defaultdict
from uuid import uuid4

from sqlalchemy import select, text

from app.models import Dictionary, Entity, MentionSplit as Split, SentenceRow, TextDoc


def ensure_table(db):
    if db.info.get("guest_workspace") and not db.scalar(text("SELECT to_regclass('mention_splits')")):
        # Ранее открытые гостевые сессии не проходят Alembic.
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(current_schema(), 29))"))
        Split.__table__.create(db.connection(), checkfirst=True)
        db.flush()


def lock_texts(db, ids):
    for tid in sorted(set(ids)):
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || ':' || CAST(:id AS text), 19))"),
                   {"id": tid})


def groups(db, ids):
    ensure_table(db)
    results = {}
    for row in db.scalars(select(Split).where(Split.text_id.in_(ids)).order_by(Split.id)):
        group = results.setdefault(row.group_id, dict(key=row.group_id, source=row.source, label=row.label,
                                                      count=0, pending=[]))
        group["count"] += 1
        if row.entity_id is None:
            matches = db.execute(
                select(Entity.id, SentenceRow.idx, SentenceRow.id).join(SentenceRow, Entity.sentence_id == SentenceRow.id)
                .where(Entity.text_id == row.text_id, SentenceRow.text == row.context,
                       Entity.start_char == row.start_char, Entity.end_char == row.end_char,
                       ~select(Split.id).where(Split.entity_id == Entity.id).exists())
                .order_by(SentenceRow.idx)
            ).all()
            group["pending"].append(dict(id=row.id, context=row.context, title=db.get(TextDoc, row.text_id).title,
                                         choices=matches))
    return list(results.values())


def names(db):
    ensure_table(db)
    return dict(db.execute(select(Split.label, Split.name).distinct()).all())


def attach(row, entity):
    # В проекции NER имя уникально и пригодно для старых отчётов, правок и выгрузок.
    row.entity_id = entity.id
    row.original, row.original_type = entity.norm, entity.etype
    entity.norm, entity.etype = row.label, row.etype


def reapply(db, tid):
    """Вызов после замены NER. Один кандидат не может получить две правки."""
    ensure_table(db)
    saved = list(db.scalars(select(Split).where(Split.text_id == tid, Split.entity_id.is_(None))))
    if not saved:
        return
    matches = defaultdict(list)
    for entity, idx, context in db.execute(
        select(Entity, SentenceRow.idx, SentenceRow.text).join(SentenceRow, SentenceRow.id == Entity.sentence_id)
        .where(Entity.text_id == tid, Entity.sentence_id.in_(
            select(SentenceRow.id).where(SentenceRow.text_id == tid, SentenceRow.text.in_({r.context for r in saved}))))
    ):
        if entity.surface == context[entity.start_char:entity.end_char]:
            matches[context, entity.start_char, entity.end_char].append((entity, idx))
    proposed = defaultdict(list)
    for row in saved:
        options = matches[row.context, row.start_char, row.end_char]
        exact = [pair for pair in options if pair[1] == row.sentence_idx]
        candidates = exact or options
        if len(candidates) == 1:
            proposed[candidates[0]].append(row)
    for (entity, idx), rows in proposed.items():
        if len(rows) == 1:
            attach(rows[0], entity)
            rows[0].sentence_idx = idx
    db.flush()


def reconnect(db, ids, anchor, target):
    ensure_table(db)
    lock_texts(db, ids)
    row = db.scalar(select(Split).where(Split.id == anchor, Split.text_id.in_(ids)).with_for_update())
    if not row or row.entity_id is not None:
        raise ValueError("Эта привязка уже изменена. Обновите страницу.")
    result = db.execute(
        select(Entity, SentenceRow.idx).join(SentenceRow, Entity.sentence_id == SentenceRow.id)
        .where(Entity.id == target, Entity.text_id == row.text_id, SentenceRow.text == row.context,
               Entity.start_char == row.start_char, Entity.end_char == row.end_char,
               ~select(Split.id).where(Split.entity_id == Entity.id).exists())
        .with_for_update(of=Entity)
    ).first()
    if not result:
        raise ValueError("Проверьте вхождение заново.")
    entity, row.sentence_idx = result
    attach(row, entity)
    refresh(db, [row.text_id])
    return {"label": row.label}


def bindings(db, surfaces):
    ensure_table(db)
    result = {}
    for label, name, original in db.execute(select(Split.label, Split.name, Split.original).distinct()):
        if label in surfaces:
            result[label] = name
        if original in surfaces:
            result[original] = original
    return result


def refresh(db, ids):
    from app.services.jobs import enqueue
    from app.services.matching import flag_name_hits

    db.flush()
    flag_name_hits(db, text_ids=ids)
    for d in db.scalars(select(Dictionary)):
        if not d.settings.get("from_entities"):
            continue
        bound = {**d.settings.get("entity_entries", {}), **bindings(db, {e.surface for e in d.entries})}
        if bound:
            d.settings = {**d.settings, "entity_entries": bound}
            enqueue(db, "match", {"dictionary_id": d.id, "text_ids": ids}, title=f"Обновление имён «{d.name}»")


def separate(db, ids, source, name, detail, etype, selected):
    from app.services.entities import ETYPE_ONE, overrides, resolve

    ensure_table(db)
    name, detail = " ".join(name.split()), " ".join(detail.split())
    if not name or etype not in ETYPE_ONE or not selected or "\0" in name + detail:
        raise ValueError("Укажите имя, класс и отметьте упоминания.")
    touched = list(db.scalars(select(Entity.text_id).where(Entity.text_id.in_(ids), Entity.id.in_(selected)).distinct()))
    lock_texts(db, touched)
    db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(current_schema(), 30))"))
    ovr = overrides(db)
    rows = db.execute(select(Entity, SentenceRow).join(SentenceRow, Entity.sentence_id == SentenceRow.id)
                      .where(Entity.text_id.in_(ids), Entity.id.in_(selected))).all()
    if len(rows) != len(set(selected)):
        raise ValueError("Вхождения изменились. Откройте контексты заново.")
    for e, sentence in rows:
        canonical, _, hidden = resolve(e.norm, e.etype, ovr, e.text_id)
        if hidden or canonical != source or sentence.text[e.start_char:e.end_char] != e.surface:
            raise ValueError("Упоминание больше не относится к этому имени. Обновите страницу.")
    if db.scalar(select(Split.id).where(Split.entity_id.in_(selected)).limit(1)):
        raise ValueError("Эти упоминания уже отделены. Сначала отмените прежнее разделение.")
    base = f"{name} ({detail})" if detail else name
    label, suffix = base, 1
    reserved = set(ovr["ovr"]) | set(ovr["glob"]) | set(ovr["glob"].values()) | set(ovr["text"].values())
    reserved.update(n for _, n in ovr["text"])
    reserved.update(n for _, n in ovr.get("local", {}))
    reserved.update(o.canonical for o in ovr["ovr"].values())
    reserved.update(names(db))
    for settings in db.scalars(select(Dictionary.settings)):
        reserved.update(settings.get("entity_entries", {}))
    while label in reserved or db.scalar(select(Entity.id).where(Entity.norm == label).limit(1)):
        suffix += 1
        label = f"{base} №{suffix}"
    key = uuid4().hex
    for entity, sentence in rows:
        row = Split(group_id=key, text_id=entity.text_id, sentence_idx=sentence.idx, context=sentence.text,
                    start_char=entity.start_char, end_char=entity.end_char, name=name, source=source,
                    label=label, etype=etype)
        attach(row, entity)
        db.add(row)
    refresh(db, sorted({e.text_id for e, _ in rows}))
    return {"label": label, "key": key, "count": len(rows)}


def undo(db, ids, key):
    ensure_table(db)
    lock_texts(db, ids)
    rows = db.execute(select(Split, Entity).outerjoin(Entity, Split.entity_id == Entity.id)
                      .where(Split.group_id == key, Split.text_id.in_(ids))).all()
    if not rows:
        raise ValueError("Разделение уже отменено или не относится к выборке.")
    for row, entity in rows:
        if entity is not None:
            entity.norm, entity.etype = row.original, row.original_type
        db.delete(row)
    refresh(db, sorted({row.text_id for row, _ in rows}))
    return {"count": len(rows)}
