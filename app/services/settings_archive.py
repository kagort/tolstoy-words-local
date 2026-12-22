"""Portable snapshots of manual corrections. References are local to the archive."""
import hashlib
import json
from datetime import datetime, timezone
from tempfile import SpooledTemporaryFile
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app import __version__
from app.models import (Corpus, CustomMap, Dictionary, EntityAlias, EntityOverride, EpochPin,
                        ManualRule, MapPin, MentionSplit, Place, TextDoc, corpus_texts)
from app.nlp.normalize import normalize_text
from app.services import manual_rules
from app.services.dictionaries import DEFAULT_SETTINGS, scope_corpora
from app.services.quicksearch import is_quick

MAX_ARCHIVE = 256 * 1024**2
SECTION_LIMITS = {"manifest": 8192, "texts": 8 * 1024**2, "corpora": 8 * 1024**2,
                  "dictionaries": 64 * 1024**2, "mentions": 64 * 1024**2,
                  **{section: 64 * 1024**2 for section in ("names", "geography", "maps", "epochs")}}

ENTRY_FIELDS = ("surface", "lemma", "lemma_norm", "upos", "match_mode", "category",
                "comment", "verified", "ambiguous", "options", "phrase")
SPLIT_FIELDS = ("sentence_idx", "context", "start_char", "end_char", "original",
                "original_type", "source", "name", "label", "etype")


def fields(row, names):
    return {k: getattr(row, k) for k in names}


def dictionary_data(d, corpora):
    settings = d.settings or {}
    allowed = set(DEFAULT_SETTINGS) | {"from_entities", "entity_entries"}
    exceptions = {str(i) for i in settings.get("names_ok_entries", [])}
    scope = scope_corpora(d)
    return {
        "name": d.name, "description": d.description,
        "settings": {k: v for k, v in settings.items() if k in allowed},
        "scope": "corpora" if scope else "all",
        "corpora": [corpora[i] for i in scope if i in corpora],
        "entries": [dict(fields(e, ENTRY_FIELDS), count_inside_names=str(e.id) in exceptions)
                    for e in d.entries],
    }


def fingerprint(raw, normalized):
    content = normalized or normalize_text(raw)
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def legacy_rules(db, ids, members):
    # The administrator still uses workspace-wide tables.
    for row in db.scalars(select(EntityOverride)):
        yield "all", ids, "name", row.norm, fields(row, ("etype", "canonical", "hidden"))
    for row in db.scalars(select(EntityAlias)):
        if row.text_id is None or row.text_id in ids:
            yield ("text" if row.text_id else "all", [row.text_id] if row.text_id else ids,
                   "name", row.norm, {"canonical": row.canonical})
    for row in db.scalars(select(Place)):
        yield "all", ids, "place", row.norm, fields(row, ("lat", "lon", "source", "label", "country", "kind"))
    for mid in db.scalars(select(CustomMap.id)):
        yield "all", ids, "image", mid, {"map_id": mid}
    for model, kind, attrs in [(EpochPin, "epoch", ("year", "layer")), (MapPin, "map", ("map_id",))]:
        for row in db.scalars(select(model)):
            if row.text_id in ids:
                yield "text", [row.text_id], kind, "", fields(row, attrs)
            elif row.corpus_id in members:
                yield row.corpus_id, members[row.corpus_id], kind, "", fields(row, attrs)


def scoped_rules(db, ids, members):
    if not manual_rules.personal(db):
        yield from legacy_rules(db, ids, members)
        return
    for row in db.scalars(select(ManualRule).where(ManualRule.text_id.in_(ids))):
        if row.corpus_id is not None and row.corpus_id not in members:
            continue
        value = dict(row.value)
        if row.map_id:
            value["map_id"] = row.map_id
        yield row.corpus_id or row.scope, [row.text_id], row.kind, row.norm, value


def export(db, target, dictionary_ids, include_maps=True, include_mentions=True):
    """Use a spooled file so that images need not all be held in memory."""
    query = select(TextDoc.id).where(TextDoc.status != "deleting")
    cid = None
    if target.startswith("corpus:") and target[7:].isdigit():
        cid = int(target[7:])
        query = query.join(corpus_texts).where(corpus_texts.c.corpus_id == cid)
    elif target.startswith("text:") and target[5:].isdigit():
        query = query.where(TextDoc.id == int(target[5:]))
    elif target == "dictionaries":
        query = query.where(False)
    elif target != "all":
        raise ValueError("Выберите текст или корпус")
    tids = {tid: f"t{i}" for i, tid in enumerate(db.scalars(query.order_by(TextDoc.id)), 1)}
    if not tids and target not in ("all", "dictionaries"):
        raise ValueError("В выбранной области нет доступных текстов")
    dictionaries = list(db.scalars(select(Dictionary).where(Dictionary.id.in_(dictionary_ids))
                                   .options(selectinload(Dictionary.entries)).order_by(Dictionary.id)))
    if len(dictionaries) != len(set(dictionary_ids)) or any(is_quick(d) for d in dictionaries):
        raise ValueError("Проверьте выбор словарей")
    if not tids and not dictionaries:
        raise ValueError("Выберите хотя бы один словарь или текст")
    members = {}
    for c, tid in db.execute(select(corpus_texts).where(corpus_texts.c.text_id.in_(tids))):
        if cid is None or cid == c:
            members.setdefault(c, []).append(tid)
    needed = set(members) | {c for d in dictionaries for c in scope_corpora(d)}
    labels = dict(db.execute(select(Corpus.id, Corpus.name).where(Corpus.id.in_(needed)).order_by(Corpus.id)).all())
    corpora = {c: f"c{i}" for i, c in enumerate(labels, 1)}
    docs = []
    for row in db.execute(select(TextDoc.id, TextDoc.title, TextDoc.author, TextDoc.source_filename,
                                 TextDoc.n_words, TextDoc.raw_text, TextDoc.norm_text)
                          .where(TextDoc.id.in_(tids)).order_by(TextDoc.id).execution_options(yield_per=1)):
        docs.append(dict(id=tids[row.id], title=row.title, author=row.author, filename=row.source_filename,
                         words=row.n_words, sha256=fingerprint(row.raw_text, row.norm_text)))
    sections = {"name": [], "place": [], "epoch": [], "map": [], "image": []}
    maps = {}
    if tids:
        for scope, bound, kind, name, value in scoped_rules(db, tids, members):
            if kind in ("map", "image"):
                if not include_maps:
                    continue
                mid = value["map_id"]
                value = {"map_id": maps.setdefault(mid, f"m{len(maps) + 1}")}
                name = ""
            sections[kind].append(dict(scope=corpora.get(scope, scope), texts=[tids[t] for t in bound],
                                       name=name, value=value))
    mentions, groups = [], {}
    if include_mentions:
        for row in db.scalars(select(MentionSplit).where(MentionSplit.text_id.in_(tids)).order_by(MentionSplit.id)):
            mentions.append(dict(fields(row, SPLIT_FIELDS), text=tids[row.text_id],
                                 group=groups.setdefault(row.group_id, f"g{len(groups)+1}"),
                                 linked=row.entity_id is not None))
    output = SpooledTemporaryFile(max_size=8 * 1024**2)
    try:
        with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
            def write(name, data):
                raw = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
                if len(raw) > SECTION_LIMITS.get(name, MAX_ARCHIVE):
                    raise ValueError("Раздел архива слишком велик. Выберите меньше текстов или словарей")
                archive.writestr(name + ".json", raw)

            write("manifest", dict(format="qvsettings", version=1, application=__version__,
                                   exported_at=datetime.now(timezone.utc).isoformat(),
                                   scope=target.split(":")[0], texts=len(docs), dictionaries=len(dictionaries),
                                   mentions=len(mentions), maps=len(maps)))
            write("texts", docs)
            write("corpora", [dict(id=corpora[c], name=labels[c], texts=[tids[t] for t in members.get(c, [])])
                              for c in labels])
            write("dictionaries", [dictionary_data(d, corpora) for d in dictionaries])
            write("names", sections["name"])
            write("geography", sections["place"])
            write("epochs", sections["epoch"])
            write("mentions", mentions)
            images = []
            for mid, ref in maps.items():
                item = db.get(CustomMap, mid)
                if not item:
                    raise ValueError("Карта изменилась во время сохранения. Повторите экспорт")
                path = f"maps/{ref}." + ("png" if item.mime == "image/png" else "jpg")
                archive.writestr(path, item.image, compress_type=ZIP_STORED)
                images.append(dict(id=ref, path=path, title=item.title, mime=item.mime, points=item.points))
            write("maps", dict(images=images, pins=sections["map"], bindings=sections["image"]))
        if output.tell() > MAX_ARCHIVE:
            raise ValueError("Архив превышает 256 МБ. Выберите меньше текстов или отключите карты")
        output.seek(0)
        return output
    except Exception:
        output.close()
        raise
