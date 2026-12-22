"""Manual corrections in registered workspaces, bound to the texts present at save time."""
from datetime import timedelta
from itertools import batched
from types import SimpleNamespace

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from app.models import ManualRule as Rule, TextDoc, corpus_texts

RETENTION = timedelta(hours=72)


def personal(db):
    return db.info.get("workspace_schema", "").startswith("account_data_")


def targets(db, scope):
    if not isinstance(scope, str) or len(scope) > 20 or not scope.isascii():
        raise ValueError("Некорректная область правки")
    query = select(TextDoc.id).where(TextDoc.created_at > func.now() - RETENTION, TextDoc.status != "deleting")
    cid = None
    if scope.startswith("corpus:") and scope[7:].isdigit():
        cid = int(scope[7:])
        if not 0 < cid <= 2147483647:
            raise ValueError("Некорректный корпус")
        query = query.join(corpus_texts).where(corpus_texts.c.corpus_id == cid)
        level = f"corpus:{cid}"
    elif scope.isdigit():
        if not 0 < int(scope) <= 2147483647:
            raise ValueError("Некорректный текст")
        query = query.where(TextDoc.id == int(scope))
        level = "text"
    elif scope == "all":
        level = "all"
    else:
        raise ValueError("Выберите текст или корпус")
    ids = list(db.scalars(query.order_by(TextDoc.id).with_for_update(read=True)))
    if not ids:
        raise ValueError("Нет доступных текстов для сохранения правки")
    return level, cid, ids


def save(db, scope, kind, changes, *, map_id=None):
    """Merge individual fields within a scope. None removes a rule."""
    level, cid, ids = targets(db, scope)
    remove = [name for name, value in changes.items() if value is None]
    if remove:
        db.execute(delete(Rule).where(Rule.scope == level, Rule.kind == kind,
                                      Rule.text_id.in_(ids), Rule.norm.in_(remove)))
    values = (dict(text_id=tid, scope=level, kind=kind, norm=name, corpus_id=cid,
                   map_id=map_id, value=value)
              for tid in ids for name, value in changes.items() if value is not None)
    stmt = insert(Rule)
    for batch in batched(values, 1000):
        db.execute(stmt.on_conflict_do_update(
            index_elements=[Rule.text_id, Rule.scope, Rule.kind, Rule.norm],
            set_={"value": Rule.value.op("||")(stmt.excluded.value), "map_id": stmt.excluded.map_id}
        ), list(batch))
    return ids


def effective(db, kind, ids=None):
    cid = db.info.get("corpus_id")
    levels = ["all", f"corpus:{cid}", "text"]
    query = (select(Rule).join(TextDoc, TextDoc.id == Rule.text_id)
             .where(Rule.kind == kind, Rule.scope.in_(levels), TextDoc.created_at > func.now() - RETENTION))
    if ids is not None:
        query = query.where(Rule.text_id.in_(ids))
    result = {}
    for rule in sorted(db.scalars(query.execution_options(populate_existing=True)), key=lambda r: levels.index(r.scope)):
        result.setdefault((rule.text_id, rule.norm), {}).update(rule.value)
    return result


def names(db):
    local, aliases = {}, {}
    for key, value in effective(db, "name").items():
        if value.get("canonical"):
            aliases[key] = value["canonical"]
        local[key] = SimpleNamespace(etype=value.get("etype"), hidden=value.get("hidden", False), canonical=None)
    return {"ovr": {}, "glob": {}, "text": aliases, "local": local}


def pin(db, sel, kind, level):
    scope = "text" if level == "text" else f"corpus:{sel.corpus_id}"
    ids = sel.texts if level == "text" else sel.ids
    if not ids:
        return None
    rows = list(db.scalars(select(Rule).where(Rule.kind == kind, Rule.scope == scope, Rule.text_id.in_(ids))))
    if len(rows) == len(ids) and all(r.value == rows[0].value for r in rows):
        return rows[0].value
    return None
