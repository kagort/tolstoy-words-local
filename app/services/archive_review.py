"""Read archive metadata and dictionaries without unpacking any files on disk."""
from collections import defaultdict
from typing import Literal
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED, ZIP_STORED
from zlib import error as ZlibError

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, TypeAdapter, model_validator
from sqlalchemy import select

from app.models import Corpus, Dictionary, DictionaryEntry, Entity, SentenceRow, TextDoc
from app.services.dictionaries import DEFAULT_SETTINGS
from app.services.jobs import enqueue
from app.services.settings_archive import SECTION_LIMITS, fingerprint


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Manifest(BaseModel):
    format: Literal["qvsettings"]
    version: Literal[1]
    texts: int
    dictionaries: int
    mentions: int
    maps: int


class Anchor(Record):
    group: str
    label: str = Field(min_length=1)
    name: str = Field(min_length=1)
    source: str
    etype: Literal["PER", "LOC", "ORG"]
    original: str
    original_type: str
    text: str
    context: str
    sentence_idx: int
    start_char: int
    end_char: int
    linked: bool

    @model_validator(mode="after")
    def valid_span(self):
        if not 0 <= self.start_char < self.end_char <= len(self.context):
            raise ValueError("Границы упоминания вне предложения")
        return self


class Doc(BaseModel):
    id: str
    _anchors: list[Anchor] = PrivateAttr(default_factory=list)
    title: str
    filename: str | None
    sha256: str = Field(pattern="^[a-f0-9]{64}$")


class Group(BaseModel):
    id: str
    name: str
    texts: list[str]


class Option(Record):
    lemma: str
    upos: str | None
    tag: str
    score: float


class Slot(Record):
    lemmas: list[str]
    form: str
    upos: list[str | None]


class Gap(Record):
    gap: Literal[1]


class Phrase(Record):
    slots: list[Slot | Gap] = Field(min_length=1, max_length=255)
    head: int

    @model_validator(mode="after")
    def check_head(self):
        if not 0 <= self.head < len(self.slots) or isinstance(self.slots[self.head], Gap):
            raise ValueError("Некорректное главное слово")
        return self


class Entry(Record):
    surface: str = Field(min_length=1, max_length=255)
    lemma: str = Field(max_length=255)
    lemma_norm: str = Field(max_length=255)
    upos: str | None = Field(max_length=8)
    match_mode: Literal["lemma", "forms"]
    category: str | None = Field(max_length=255)
    comment: str | None
    verified: bool
    ambiguous: bool
    options: list[Option]
    phrase: Phrase | None
    count_inside_names: bool


class Settings(Record):
    include_participles: bool = False
    include_gerunds: bool = False
    merge_propn: bool = True
    count_names: bool = False
    no_categories: bool = False
    from_entities: bool = False
    entity_entries: dict[str, str] = Field(default_factory=dict)


class Lexicon(Record):
    name: str = Field(min_length=1, max_length=255)
    description: str | None
    settings: Settings
    scope: Literal["all", "corpora"]
    corpora: list[str]
    entries: list[Entry]


def read(file, *, full=False):
    try:
        with ZipFile(file) as archive:
            def parse(section, model):
                limit = SECTION_LIMITS.get(section, 64 * 1024**2)
                matches = [i for i in archive.infolist() if i.filename == section + ".json"]
                if len(matches) != 1 or matches[0].compress_type not in (ZIP_STORED, ZIP_DEFLATED):
                    raise ValueError
                info = matches[0]
                if info.file_size > limit:
                    raise ValueError
                with archive.open(info) as stream:
                    raw = stream.read(limit + 1)
                if len(raw) > limit or b"\\u0000" in raw:
                    raise ValueError
                return TypeAdapter(model).validate_json(raw)

            manifest = parse("manifest", Manifest)
            docs = parse("texts", list[Doc])
            by_id = {doc.id: doc for doc in docs}
            anchors = parse("mentions", list[Anchor])
            if len(anchors) != manifest.mentions:
                raise ValueError
            for anchor in anchors:
                by_id[anchor.text]._anchors.append(anchor)
            groups = parse("corpora", list[Group])
            dictionaries = parse("dictionaries", list[Lexicon])
            if (len(docs) != manifest.texts or len(dictionaries) != manifest.dictionaries
                    or len(by_id) != len(docs) or len({g.id for g in groups}) != len(groups)):
                raise ValueError
            if full:
                from app.services.archive_import import load
                package = load(archive, parse, by_id, groups, dictionaries)
                if len(package.images) != manifest.maps:
                    raise ValueError
                return package
            if any(not g.id for g in groups):
                raise ValueError
            return docs, {g.id: g.name for g in groups}, dictionaries
    except (BadZipFile, KeyError, RuntimeError, ValueError, OSError, EOFError, ZlibError, OverflowError) as exc:
        raise ValueError("Проверьте формат архива .qvsettings версии 1 и размер разделов.") from exc


def inspect_mentions(db, tid, anchors, unchanged):
    # After an edit even the original sentence number can point to a different repetition.
    if not anchors:
        return 0
    needed = {(a.context, a.start_char, a.end_char) for a in anchors}
    matches = defaultdict(list)
    query = (select(Entity.id, SentenceRow.idx, SentenceRow.text, Entity.start_char,
                    Entity.end_char, Entity.surface).join(SentenceRow, Entity.sentence_id == SentenceRow.id)
             .where(Entity.text_id == tid).execution_options(yield_per=500))
    for eid, idx, sentence, start, end, surface in db.execute(query):
        key = sentence, start, end
        if key in needed and sentence[start:end] == surface:
            matches[key].append((eid, idx))
    proposals = defaultdict(int)
    for a in anchors:
        if not a.linked:
            continue
        candidates = matches[a.context, a.start_char, a.end_char]
        if unchanged:
            candidates = [pair for pair in candidates if pair[1] == a.sentence_idx] or candidates
        if len(candidates) == 1:
            proposals[candidates[0][0]] += 1
    return sum(n == 1 for n in proposals.values())


def compare(db, docs):
    by_digest, by_title, by_file = defaultdict(set), defaultdict(set), defaultdict(set)
    titles = {}
    if docs:
        rows = select(TextDoc.id, TextDoc.title, TextDoc.source_filename, TextDoc.raw_text, TextDoc.norm_text).where(
            TextDoc.status != "deleting").execution_options(yield_per=1)
        for tid, title, filename, raw, normalized in db.execute(rows):
            titles[tid] = title
            by_digest[fingerprint(raw, normalized)].add(tid)
            by_title[title].add(tid)
            if filename:
                by_file[filename].add(tid)
    result = []
    for doc in docs:
        exact = by_digest[doc.sha256]
        matches = exact or (by_title[doc.title] | by_file[doc.filename])
        if len(exact) == 1:
            status = "Содержание совпадает"
        elif exact:
            status = "Несколько одинаковых текстов"
        elif matches:
            status = "Содержание отличается"
        else:
            status = "Текст не найден"
        unique = 0
        if len(matches) == 1:
            unique = inspect_mentions(db, next(iter(matches)), doc._anchors, bool(exact))
        result.append(dict(ref=doc.id, default=next(iter(exact)) if len(exact) == 1 else None,
                           title=doc.title, matches=[titles[i] for i in sorted(matches)], status=status,
                           mentions=len(doc._anchors), unique=unique))
    return result


def restore(db, groups, dictionaries, indices):
    if not indices or any(i < 0 or i >= len(dictionaries) for i in indices):
        raise ValueError("Отметьте словари для восстановления")
    corpora = dict(db.execute(select(Corpus.name, Corpus.id)).all())
    taken = set(db.scalars(select(Dictionary.name)))
    restored = []
    for i in sorted(set(indices)):
        item = dictionaries[i]
        cids = []
        if item.scope == "corpora":
            if not item.corpora or any(groups.get(c) not in corpora for c in item.corpora):
                raise ValueError("Сначала создайте одноимённые корпуса для словаря «" + item.name + "»")
            cids = [corpora[groups[c]] for c in item.corpora]
        name = item.name
        number = 1
        while name in taken:
            number += 1
            suffix = f" ({number})"
            name = item.name[:255-len(suffix)] + suffix
        taken.add(name)
        settings = {**DEFAULT_SETTINGS, **item.settings.model_dump(exclude_unset=True), "corpus_ids": cids}
        d = Dictionary(name=name, description=item.description, settings=settings)
        entries = [DictionaryEntry(**e.model_dump(exclude={"count_inside_names"})) for e in item.entries]
        d.entries = entries
        db.add(d)
        db.flush()
        exceptions = [e.id for e, src in zip(entries, item.entries) if src.count_inside_names]
        d.settings = {**settings, "names_ok_entries": exceptions}
        enqueue(db, "match", {"dictionary_id": d.id}, title=f"Сопоставление словаря «{name}»")
        restored.append(name)
    return restored
