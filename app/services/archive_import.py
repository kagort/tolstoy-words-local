"""Validated, workspace-local import. Both preview and commit build the same plan."""
from collections import Counter, defaultdict
from dataclasses import dataclass
import hashlib
import json
from typing import Literal
from uuid import uuid4

from pydantic import Field, model_validator
from sqlalchemy import func, select

from app.models import (Corpus, CustomMap, Entity, EntityAlias, EntityOverride, EpochPin,
                        ManualRule, MapPin, MentionSplit, Place, SentenceRow, TextDoc, corpus_texts)
from app.services import geo, manual_rules, mention_splits
from app.services.archive_review import Record
from app.services.settings_archive import fingerprint


class Name(Record):
    etype: Literal["PER", "LOC", "ORG"] | None = None
    canonical: str | None = None
    hidden: bool = False


class Location(Record):
    source: Literal["auto", "manual", "none"] = "auto"
    lat: float | None = Field(None, ge=-90, le=90)
    lon: float | None = Field(None, ge=-180, le=180)
    country: str | None = Field(None, max_length=8)
    label: str | None = None
    kind: str | None = None

    @model_validator(mode="after")
    def coords(self):
        if (self.lat is None) != (self.lon is None) or (self.source == "manual" and self.lat is None):
            raise ValueError
        if self.kind and self.kind not in geo.EDIT_KINDS:
            raise ValueError
        return self


class Epoch(Record):
    year: int = Field(ge=-2000, le=2026)
    layer: int = Field(ge=-2000, le=2026)


class Binding(Record):
    map_id: str


class Rule(Record):
    scope: str
    texts: list[str] = Field(min_length=1)
    name: str
    value: dict


class Point(Record):
    id: str = Field(pattern="^[a-zA-Z0-9_-]{1,64}$")
    name: str = Field(min_length=1, max_length=200)
    kind: Literal["city","country","region","water","forest","mountain","building","station","other"] = "other"
    entity: str | None = Field(None, max_length=500)
    variants: list[str] = Field(max_length=20)
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)


class Image(Record):
    id: str = Field(pattern="^m[0-9]+$")
    path: str
    title: str = Field(min_length=1, max_length=120)
    mime: Literal["image/png", "image/jpeg"]
    points: list[Point]


class Maps(Record):
    images: list[Image]
    pins: list[Rule]
    bindings: list[Rule]


@dataclass
class Package:
    docs: dict
    groups: dict
    dictionaries: list
    rules: list
    images: dict


def load(archive, parse, docs, groups, dictionaries):
    groups = {g.id: g for g in groups}
    if any(not c.startswith("c") or not set(g.texts) <= docs.keys() for c, g in groups.items()):
        raise ValueError
    if len(archive.namelist()) != len(set(archive.namelist())):
        raise ValueError
    maps = parse("maps", Maps)
    images = {}
    total = 0
    for m in maps.images:
        png = m.mime == "image/png"
        if m.id in images or m.path != f"maps/{m.id}." + ("png" if png else "jpg"):
            raise ValueError
        info = archive.getinfo(m.path)
        total += info.file_size
        if info.file_size > 8 * 1024**2 or total > 256 * 1024**2:
            raise ValueError
        data = archive.read(info)
        if png:
            if not data.startswith(b"\x89PNG\r\n\x1a\n") or data[12:16] != b"IHDR":
                raise ValueError
        elif not data.startswith(b"\xff\xd8\xff") or b"\xff\xd9" not in data[-1024:]:
            raise ValueError
        if len({p.id for p in m.points}) != len(m.points):
            raise ValueError
        images[m.id] = dict(title=m.title, mime=m.mime, image=data, points=[p.model_dump() for p in m.points])
    rules = []
    allowed = {"text": docs.keys(), "all": docs.keys(), **{ref: set(g.texts) for ref, g in groups.items()}}
    for kind, model, rows in [
        ("name", Name, parse("names", list[Rule])), ("place", Location, parse("geography", list[Rule])),
        ("epoch", Epoch, parse("epochs", list[Rule])), ("map", Binding, maps.pins), ("image", Binding, maps.bindings)
    ]:
        for row in rows:
            if not set(row.texts) <= allowed[row.scope] or (kind in ("name", "place")) != bool(row.name.strip()):
                raise ValueError
            if (kind in ("map", "epoch") and row.scope == "all") or (kind == "image" and row.scope != "all"):
                raise ValueError
            value = model.model_validate(row.value).model_dump(exclude_unset=True)
            if not value or (model is Binding and value["map_id"] not in images):
                raise ValueError
            if kind == "epoch" and (not value["year"] or not value["layer"]):
                raise ValueError
            if kind == "place" and geo.key(row.name) != row.name:
                raise ValueError
            rules.append((kind, row, value))
    return Package(docs, groups, dictionaries, rules, images)


class Selection(Record):
    texts: dict[str, int] = Field(default_factory=dict)
    corpora: dict[str, int] = Field(default_factory=dict)
    sections: set[Literal["name", "place", "map", "epoch", "mention"]] = Field(default_factory=set)
    confirm_changed: bool = False
    choices: dict[str, int] = Field(default_factory=dict)
    mode: Literal["keep", "replace", "manual"] = "keep"
    replace: set[int] = Field(default_factory=set)


SECTIONS = {"name": "Имя", "place": "Место", "epoch": "Эпоха", "map": "Закрепление карты",
            "image": "Карта", "mention": "Разделение"}


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def image_key(image):
    points = [Point.model_validate(p).model_dump() for p in image["points"]]
    return digest({**image, "points": points, "image": hashlib.sha256(image["image"]).hexdigest()})


def describe(value):
    if not value:
        return "—"
    labels = {"etype": "класс", "canonical": "объединить с", "hidden": "скрыть", "lat": "широта",
              "lon": "долгота", "label": "название", "year": "год", "layer": "слой", "map_id": "карта",
              "source": "источник", "kind": "вид", "country": "страна", "name": "имя"}
    def show(v):
        if v is None:
            return "сброс"
        if isinstance(v, bool):
            return "да" if v else "нет"
        return str(v)
    return ", ".join(f"{labels.get(k,k)} — {show(v)}" for k,v in value.items())


def matched_targets(db, package, sel, commit):
    if not sel.texts or len(set(sel.texts.values())) != len(sel.texts) or not sel.texts.keys() <= package.docs.keys():
        raise ValueError("Выберите разные целевые тексты")
    if not sel.corpora.keys() <= package.groups.keys() or len(set(sel.corpora.values())) != len(sel.corpora):
        raise ValueError("Проверьте выбранные корпуса")
    if any(not 0 < i <= 2147483647 for i in (*sel.texts.values(), *sel.corpora.values())):
        raise ValueError("Недопустимый номер текста или корпуса")
    ids = sorted(sel.texts.values())
    if commit:
        mention_splits.lock_texts(db, ids)
    query = select(TextDoc).where(TextDoc.id.in_(ids), TextDoc.status == "ready").order_by(TextDoc.id)
    if manual_rules.personal(db):
        query = query.where(TextDoc.created_at > func.now() - manual_rules.RETENTION)
    docs = {d.id: d for d in db.scalars(query.with_for_update() if commit else query)}
    if len(docs) != len(ids):
        raise ValueError("Текст удалён, устарел или ещё обрабатывается. Обновите проверку")
    changed = set()
    for ref, tid in sel.texts.items():
        doc = docs[tid]
        if fingerprint(doc.raw_text, doc.norm_text) != package.docs[ref].sha256:
            changed.add(tid)
    if commit and changed and not sel.confirm_changed:
        raise ValueError("Подтвердите применение к изменённым редакциям")
    return docs, changed


class Plan:
    def __init__(self, db, package, sel, commit=False):
        self.db, self.package, self.sel = db, package, sel
        self.personal = manual_rules.personal(db)
        self.docs, self.changed = matched_targets(db, package, sel, commit)
        self.corpora = dict(db.execute(select(Corpus.id, Corpus.name).where(
            Corpus.id.in_(sel.corpora.values()))).all())
        if len(self.corpora) != len(sel.corpora):
            raise ValueError("Обновите список корпусов")
        self.members = set(db.execute(select(corpus_texts).where(
            corpus_texts.c.text_id.in_(self.docs))).all())
        self.counts = Counter()
        self.issues, self.conflicts, self.actions, self.examples = [], [], [], []
        self.images, self.map_titles = {}, {}
        self.state = [(tid, doc.title, fingerprint(doc.raw_text, doc.norm_text)) for tid, doc in sorted(self.docs.items())]
        self.state.append(self.corpora)
        self.resolved_labels = defaultdict(set)
        if "mention" in sel.sections:
            self.mentions()
        self.rules()
        self.token = digest([self.state, self.issues, self.conflicts, sel.texts, sel.corpora,
                             sorted(sel.sections), sel.choices])

    def result(self):
        return dict(token=self.token, counts=self.counts, conflicts=self.conflicts, issues=self.issues,
                    examples=self.examples, changed=[self.docs[t].title for t in sorted(self.changed)])

    def issue(self, title, reason, **details):
        self.issues.append(dict(title=title, reason=reason, **details))

    def change(self, title, kind, key, old, new, obj=None):
        self.state.append((kind, key, old, new))
        if kind == "mention":
            anchor, entity, sentence, previous = obj
            self.state.append((anchor.model_dump(), entity.surface, sentence.text, previous.id if previous else None))
        if old is not None and new.items() <= old.items():
            self.counts["same"] += 1
            return
        conflict = None
        if old is not None and any(k in old and old[k] != v for k, v in new.items()):
            conflict = len(self.conflicts)
            def label(value):
                if kind == "map":
                    return self.map_titles.get(value["map_id"], "Карта")
                return describe(value)
            self.conflicts.append(dict(title=title, current=label(old), incoming=label(new)))
        else:
            self.counts["new"] += 1
            if len(self.examples) < 30:
                self.examples.append(title if kind in ("image","map") else title + " · " + describe(new))
        self.actions.append((conflict, kind, key, new, obj))

    def mentions(self):
        db = self.db
        current = {s.entity_id: s for s in db.scalars(select(MentionSplit).where(
            MentionSplit.text_id.in_(self.docs), MentionSplit.entity_id.is_not(None)))}
        for ref, tid in sorted(self.sel.texts.items()):
            anchors = self.package.docs[ref]._anchors
            if not anchors:
                continue
            wanted = {a.context[a.start_char:a.end_char] for a in anchors}
            by_surface, exact = defaultdict(list), defaultdict(list)
            rows = db.execute(select(Entity, SentenceRow).join(SentenceRow, SentenceRow.id == Entity.sentence_id)
                              .where(Entity.text_id == tid).order_by(SentenceRow.idx, Entity.start_char, Entity.id))
            for entity, sentence in rows:
                if entity.surface not in wanted or sentence.text[entity.start_char:entity.end_char] != entity.surface:
                    continue
                by_surface[entity.surface].append((entity, sentence))
                exact[sentence.text, entity.start_char, entity.end_char].append((entity, sentence))
            proposals = []
            for i, a in enumerate(anchors):
                ident = f"{ref}-{i}"
                options = exact[a.context, a.start_char, a.end_char]
                if tid not in self.changed:
                    options = [p for p in options if p[1].idx == a.sentence_idx] or options
                surface = a.context[a.start_char:a.end_char]
                candidates = options or by_surface[surface]
                if ident in self.sel.choices:
                    chosen = next((p for p in candidates if p[0].id == self.sel.choices[ident]), None)
                    if not chosen:
                        raise ValueError("Вхождение изменилось. Повторите проверку")
                else:
                    chosen = options[0] if len(options) == 1 and a.linked else None
                proposals.append((ident, a, chosen, candidates))
            taken = Counter(p[0].id for _, _, p, _ in proposals if p)
            for ident, a, chosen, candidates in proposals:
                title = f"{self.docs[tid].title} · {a.label} · {a.context}"
                if not chosen or taken[chosen[0].id] > 1:
                    choices = [dict(id=e.id, label=f"№ {s.idx}, позиция {e.start_char+1} · {s.text}")
                               for e,s in candidates[:100]]
                    reason = "Выберите вхождение" if choices else "Совпадений нет"
                    if len(candidates) > len(choices):
                        reason += f" (показаны первые {len(choices)} из {len(candidates)})"
                    self.issue(title, reason,
                               ref=ident, choices=choices)
                    continue
                entity, sentence = chosen
                old = current.get(entity.id)
                saved = dict(label=old.label, etype=old.etype, name=old.name) if old else None
                self.resolved_labels[tid].add(a.label)
                self.change(title, "mention", (tid, entity.id, a.group), saved,
                            dict(label=a.label, etype=a.etype, name=a.name), (a, entity, sentence, old))

    def rules(self):
        db, sel = self.db, self.sel
        current = {}
        if self.personal:
            for r in db.scalars(select(ManualRule).where(ManualRule.text_id.in_(self.docs))):
                current[r.text_id, r.scope, r.kind, r.norm] = r
        else:
            from app.services.settings_archive import legacy_rules
            members = defaultdict(list)
            for cid, tid in sorted(self.members):
                members[cid].append(tid)
            for scope, ids, kind, name, value in legacy_rules(db, self.docs, members):
                for tid in ids:
                    current.setdefault((tid, scope, kind, name), {}).update(value)
        if "map" in sel.sections:
            for m in db.scalars(select(CustomMap).order_by(CustomMap.id)):
                self.images[image_key(dict(title=m.title, image=m.image, mime=m.mime, points=m.points))] = m.id
                self.map_titles[m.id] = m.title
        self.map_refs = {}
        for ref, data in self.package.images.items():
            h = image_key(data)
            key = self.images.get(h, "new:" + h)
            self.map_refs[ref] = key
            self.map_titles[key] = data["title"] + (" (новая копия)" if key.startswith("new:") else "")
        names = defaultdict(set)
        if self.changed:
            for tid, name in db.execute(select(Entity.text_id, Entity.norm).where(
                    Entity.text_id.in_(self.changed)).distinct()):
                names[tid].add(name)
        incoming = {}
        for kind, rule, value in self.package.rules:
            if ("map" if kind == "image" else kind) not in sel.sections:
                continue
            for ref in rule.texts:
                if ref not in sel.texts:
                    continue
                tid = sel.texts[ref]
                scope = rule.scope
                if scope not in ("all", "text"):
                    cid = sel.corpora.get(scope)
                    if (cid, tid) not in self.members:
                        self.issue(self.docs[tid].title + " · " + (rule.name or SECTIONS[kind]),
                                   "Нет привязки к корпусу «" + self.package.groups[scope].name + "»")
                        continue
                    scope = f"corpus:{cid}" if self.personal else cid
                name = rule.name
                if kind in ("image", "map"):
                    mid = self.map_refs[value["map_id"]]
                    value_for_text = {"map_id": mid}
                    if kind == "image":
                        name = mid
                else:
                    value_for_text = value
                key = tid, scope, kind, name
                collected = incoming.setdefault(key, {})
                collected.update(value_for_text)
        # Follow renamed variants when deciding which rules still have a source in an edited text.
        for tid in self.changed:
            names[tid].update(self.resolved_labels[tid])
            aliases = defaultdict(set)
            for (t, _, kind, name), value in incoming.items():
                if t == tid and kind == "name" and value.get("canonical"):
                    aliases[name].add(value["canonical"])
            pending = list(names[tid])
            while pending:
                for target in aliases.get(pending.pop(), ()):
                    if target not in names[tid]:
                        names[tid].add(target)
                        pending.append(target)
        places = {t: {geo.key(n) for n in ns} for t, ns in names.items()}
        legacy_seen = {}
        for key, value in incoming.items():
            tid, scope, kind, name = key
            area = {"all": "все тексты", "text": "текст"}.get(scope)
            if not area:
                area = self.corpora[int(str(scope).split(":")[-1])]
            title = " · ".join([self.docs[tid].title, area, SECTIONS[kind],
                                self.map_titles.get(value.get("map_id"), name)]).rstrip(" ·")
            if tid in self.changed and ((kind == "name" and name not in names[tid]) or
                                        (kind == "place" and name not in places.get(tid, set()))):
                self.issue(title, "В новой редакции такое имя не найдено")
                continue
            obj = current.get(key)
            if self.personal:
                old = ({"map_id": obj.map_id} if kind == "image" else obj.value) if obj else None
            else:
                if kind in ("name","place") and scope != "all" and not (
                        kind == "name" and scope == "text" and set(value) == {"canonical"}):
                    self.issue(title, "Эта область недоступна в схеме администратора")
                    continue
                old = obj
                if scope != "text":
                    legacy_key = scope, kind, name
                    if legacy_key in legacy_seen:
                        if value != legacy_seen[legacy_key]:
                            raise ValueError("Разные правила для одной области администратора. Импортируйте по одному тексту")
                        continue
                    legacy_seen[legacy_key] = value
            self.change(title, kind, key, old, value, obj)


    def apply(self, token):
        if token != self.token:
            raise ValueError("Данные изменились после просмотра. Проверьте архив ещё раз")
        db, sel = self.db, self.sel
        groups, images, affected = {}, {}, set()
        saved = 0
        for conflict, kind, key, value, obj in self.actions:
            if conflict is not None and sel.mode != "replace" and not (
                    sel.mode == "manual" and conflict in sel.replace):
                continue
            saved += 1
            if kind == "mention":
                anchor, entity, sentence, old = obj
                group = groups.setdefault(anchor.group, uuid4().hex)
                if old:
                    entity.norm, entity.etype = old.original, old.original_type
                    db.delete(old)
                    db.flush()
                row = MentionSplit(group_id=group, text_id=entity.text_id, source=anchor.source,
                                   context=sentence.text, sentence_idx=sentence.idx,
                                   start_char=entity.start_char, end_char=entity.end_char, **value)
                mention_splits.attach(row, entity)
                db.add(row)
                affected.add(entity.text_id)
                continue
            tid, scope, _, name = key
            mid = value.get("map_id")
            if mid and mid.startswith("new:"):
                if mid not in images:
                    ref = next(r for r, key_id in self.map_refs.items() if key_id == mid)
                    images[mid] = uuid4().hex
                    db.add(CustomMap(id=images[mid], **self.package.images[ref]))
                    db.flush()
                mid = images[mid]
                value = {"map_id": mid}
            if kind == "name":
                affected.add(tid)
            if self.personal:
                cid = int(scope[7:]) if scope.startswith("corpus:") else None
                if not obj:
                    obj = ManualRule(text_id=tid, scope=scope, kind=kind, norm=mid if kind == "image" else name,
                                     corpus_id=cid, value={})
                    db.add(obj)
                obj.map_id = mid
                if kind != "image":
                    obj.value = {**obj.value, **value}
            else:
                self.apply_legacy(tid, scope, kind, name, value)
        db.flush()
        if affected:
            mention_splits.refresh(db, sorted(affected))
        return saved

    def apply_legacy(self, tid, scope, kind, name, value):
        db = self.db
        if kind == "image":
            return
        if kind == "name":
            if "canonical" in value:
                query = select(EntityAlias).where(EntityAlias.norm == name,
                    EntityAlias.text_id == tid if scope == "text" else EntityAlias.text_id.is_(None))
                for old in db.scalars(query):
                    db.delete(old)
            if scope == "text":
                if value.get("canonical"):
                    db.add(EntityAlias(text_id=tid, norm=name, canonical=value["canonical"]))
                return
            row = db.get(EntityOverride, name) or EntityOverride(norm=name)
        elif kind == "place":
            row = db.get(Place, name) or Place(norm=name)
        else:
            model = MapPin if kind == "map" else EpochPin
            attrs = {"text_id": tid} if scope == "text" else {"corpus_id": scope}
            row = db.scalar(select(model).filter_by(**attrs)) or model(**attrs)
        for k, v in value.items():
            setattr(row, k, v)
        db.add(row)
