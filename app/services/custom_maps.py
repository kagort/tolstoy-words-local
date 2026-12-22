"""Координаты относятся к изображению. Упоминания всегда относятся к текущей выборке."""

import re
from collections import defaultdict

from sqlalchemy import select

from app.models import MapPin, SentenceRow
from app.nlp.tree import norm
from app.services import entities


def pins(db, sel):
    # Нынешние гостевые сессии создаются из metadata. Для открытых до
    # обновления сессий отдельная временная БД не проходила миграцию Alembic.
    if db.info.get("guest_workspace"):
        from sqlalchemy import text
        from app.models import CustomMap

        if not db.scalar(text("SELECT to_regclass('map_pins')")):
            CustomMap.__table__.create(db.connection(), checkfirst=True)
            MapPin.__table__.create(db.connection(), checkfirst=True)
            db.commit()
    from app.services import manual_rules
    if manual_rules.personal(db):
        result = {}
        for level, enabled in (("text", len(sel.texts) == 1), ("corpus", sel.corpus_id)):
            if enabled:
                result[level] = (manual_rules.pin(db, sel, "map", level) or {}).get("map_id")
        return result
    result = {}
    if len(sel.texts) == 1:
        result["text"] = db.scalar(select(MapPin.map_id).where(MapPin.text_id == sel.texts[0]))
    if sel.corpus_id:
        result["corpus"] = db.scalar(select(MapPin.map_id).where(MapPin.corpus_id == sel.corpus_id))
    return result


def occurrences(db, ids, points):
    """Связанные места используют NER. Для ручных вариантов ищем целые слова в исходных предложениях."""
    targets = defaultdict(set)
    literals = defaultdict(set)
    hits = defaultdict(lambda: defaultdict(set))
    for point in points:
        if point["entity"]:
            targets[point["entity"]].add(point["id"])
        variants = list(point["variants"])
        if not point["entity"]:
            variants.append(point["name"])
        for variant in variants:
            literals[norm(variant)].add(point["id"])

    if targets:
        for sid, _, _, _, name, _, start, end in entities._canonical_rows(db, ids, "LOC"):
            for key in targets.get(name, ()):
                hits[key][sid].add((start, end))

    if literals:
        # Группируем варианты по первой букве. Несколько точек могут иметь общий вариант.
        by_first = defaultdict(list)
        for phrase in literals:
            by_first[phrase[0]].append(phrase)
        patterns = {c: re.compile(r"(?<!\w)(?=(" + "|".join(map(re.escape, sorted(words, key=len, reverse=True))) + r")(?!\w))")
                    for c, words in by_first.items()}
        rows = select(SentenceRow.id, SentenceRow.text).where(SentenceRow.text_id.in_(ids))
        for sid, sentence in db.execute(rows.execution_options(yield_per=500)):
            text = norm(sentence)
            for c in set(text).intersection(patterns):
                for match in patterns[c].finditer(text):
                    for key in literals[match[1]]:
                        hits[key][sid].add(match.span(1))

    # При перекрытии варианта и распознанного имени считаем одно упоминание.
    for sentences in hits.values():
        for sid, spans in sentences.items():
            merged = []
            for start, end in sorted(spans):
                if merged and start < merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], end))
                else:
                    merged.append((start, end))
            sentences[sid] = merged
    return hits


def place_contexts(db, ids, point):
    marks = occurrences(db, ids, [point])[point["id"]]
    return {"total": sum(map(len, marks.values())),
            "sentences": entities._sentences(db, sorted(marks)[:100], marks)}
