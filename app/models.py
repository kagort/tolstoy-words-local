"""Модель данных (§7 ТЗ, упрощённая для MVP)."""

from __future__ import annotations

from contextvars import ContextVar
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

corpus_texts = Table(
    "corpus_texts",
    Base.metadata,
    Column("corpus_id", ForeignKey("corpora.id", ondelete="CASCADE"), primary_key=True),
    Column("text_id", ForeignKey("texts.id", ondelete="CASCADE"), primary_key=True),
)


# кто сейчас работает (имя, введённое при входе): ставит AuthMiddleware на время запроса; сохраняется в created_by
# текстов, корпусов и словарей — чтобы при удалении было видно, что данные загрузил другой человек
CURRENT_USER: ContextVar[str | None] = ContextVar("current_user", default=None)


def _current_user() -> str | None:
    u = CURRENT_USER.get()
    return u[:100] if u else None


class TextDoc(Base):
    __tablename__ = "texts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(500))
    author: Mapped[str | None] = mapped_column(String(500))
    year_from: Mapped[int | None] = mapped_column(Integer)
    year_to: Mapped[int | None] = mapped_column(Integer)
    genre: Mapped[str | None] = mapped_column(String(255))
    source_type: Mapped[str] = mapped_column(String(32), default="natural")  # natural | generated | other
    generator: Mapped[str | None] = mapped_column(Text)  # модель/промпт для сгенерированных текстов
    meta: Mapped[dict] = mapped_column(JSONB, default=dict)
    source_filename: Mapped[str | None] = mapped_column(String(500))
    raw_text: Mapped[str] = mapped_column(Text)
    norm_text: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), default="uploaded")  # uploaded|queued|processing|ready|error|deleting
    error: Mapped[str | None] = mapped_column(Text)
    pipeline_version: Mapped[str | None] = mapped_column(String(100))
    n_sentences: Mapped[int] = mapped_column(Integer, default=0)
    n_tokens: Mapped[int] = mapped_column(Integer, default=0)
    n_words: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by: Mapped[str | None] = mapped_column(String(100), default=_current_user)

    corpora: Mapped[list[Corpus]] = relationship(secondary=corpus_texts, back_populates="texts")

    @property
    def years(self) -> str:
        if self.year_from and self.year_to and self.year_to != self.year_from:
            return f"{self.year_from}–{self.year_to}"
        return str(self.year_from or "")


class Corpus(Base):
    __tablename__ = "corpora"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True)
    description: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by: Mapped[str | None] = mapped_column(String(100), default=_current_user)

    texts: Mapped[list[TextDoc]] = relationship(secondary=corpus_texts, back_populates="corpora", order_by="TextDoc.id")


# уровни разбора предложения (двухступенчатая обработка, волна 1)
PARSE_FAST = 1  # предварительный разбор быстрым парсером (Natasha) — для статистики всего текста
PARSE_PRECISE = 2  # разбор основным парсером (NLP_BACKEND, обычно Stanza) — по нему ищутся вхождения словарей


class SentenceRow(Base):
    __tablename__ = "sentences"
    __table_args__ = (UniqueConstraint("text_id", "idx"), Index("ix_sentences_text_level", "text_id", "parse_level"))

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    text_id: Mapped[int] = mapped_column(ForeignKey("texts.id", ondelete="CASCADE"), index=True)
    idx: Mapped[int] = mapped_column(Integer)
    paragraph_idx: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    n_words: Mapped[int] = mapped_column(Integer)
    tree_depth: Mapped[int] = mapped_column(SmallInteger)
    n_clauses: Mapped[int] = mapped_column(SmallInteger)
    sent_type: Mapped[str] = mapped_column(String(16))
    is_direct_speech: Mapped[bool] = mapped_column(Boolean, default=False)
    has_homogeneous: Mapped[bool] = mapped_column(Boolean, default=False)
    has_participial: Mapped[bool] = mapped_column(Boolean, default=False)
    has_gerund: Mapped[bool] = mapped_column(Boolean, default=False)
    parse_level: Mapped[int] = mapped_column(SmallInteger, default=PARSE_PRECISE, server_default=str(PARSE_PRECISE))


class TokenRow(Base):
    __tablename__ = "tokens"
    __table_args__ = (
        UniqueConstraint("sentence_id", "idx"),
        Index("ix_tokens_lemma_norm", "lemma_norm"),
        Index("ix_tokens_form_norm", "form_norm"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    sentence_id: Mapped[int] = mapped_column(ForeignKey("sentences.id", ondelete="CASCADE"))
    text_id: Mapped[int] = mapped_column(Integer, index=True)
    idx: Mapped[int] = mapped_column(SmallInteger)
    form: Mapped[str] = mapped_column(Text)
    form_norm: Mapped[str] = mapped_column(Text)
    lemma: Mapped[str] = mapped_column(Text)
    lemma_norm: Mapped[str] = mapped_column(Text)
    upos: Mapped[str] = mapped_column(String(8))
    feats: Mapped[str] = mapped_column(Text)  # формат CoNLL-U: Case=Nom|Number=Sing
    head: Mapped[int] = mapped_column(SmallInteger)
    deprel: Mapped[str] = mapped_column(String(32))
    start_char: Mapped[int] = mapped_column(Integer)
    end_char: Mapped[int] = mapped_column(Integer)


class Dictionary(Base):
    __tablename__ = "dictionaries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True)
    description: Mapped[str | None] = mapped_column(Text)
    # include_participles / include_gerunds / merge_propn
    settings: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by: Mapped[str | None] = mapped_column(String(100), default=_current_user)
    matched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    entries: Mapped[list[DictionaryEntry]] = relationship(
        back_populates="dictionary", cascade="all, delete-orphan", order_by="DictionaryEntry.id"
    )


class DictionaryEntry(Base):
    __tablename__ = "dictionary_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    dictionary_id: Mapped[int] = mapped_column(ForeignKey("dictionaries.id", ondelete="CASCADE"), index=True)
    surface: Mapped[str] = mapped_column(String(255))
    lemma: Mapped[str] = mapped_column(String(255))
    lemma_norm: Mapped[str] = mapped_column(String(255), index=True)
    upos: Mapped[str | None] = mapped_column(String(8))
    match_mode: Mapped[str] = mapped_column(String(16), default="lemma")  # lemma | forms
    category: Mapped[str | None] = mapped_column(String(255))
    comment: Mapped[str | None] = mapped_column(Text)
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    ambiguous: Mapped[bool] = mapped_column(Boolean, default=False)
    options: Mapped[list] = mapped_column(JSONB, default=list)
    # словосочетание: {"slots": [...], "head": k} (см. app/services/phrases.py); None — одно слово
    phrase: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), nullable=True)

    dictionary: Mapped[Dictionary] = relationship(back_populates="entries")


class Hit(Base):
    """Вхождение слова словаря в корпус (с ролью токена)."""

    __tablename__ = "dictionary_hits"
    __table_args__ = (
        UniqueConstraint("entry_id", "token_id"),
        Index("ix_hits_dict_text", "dictionary_id", "text_id"),
        Index("ix_hits_token_id", "token_id"),
        Index("ix_hits_text_id", "text_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey("dictionary_entries.id", ondelete="CASCADE"), index=True)
    dictionary_id: Mapped[int] = mapped_column(Integer)
    token_id: Mapped[int] = mapped_column(ForeignKey("tokens.id", ondelete="CASCADE"))
    sentence_id: Mapped[int] = mapped_column(BigInteger, index=True)
    text_id: Mapped[int] = mapped_column(Integer)
    token_idx: Mapped[int] = mapped_column(SmallInteger)
    form: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String(32))
    role_subtype: Mapped[str | None] = mapped_column(String(64))
    role_detail: Mapped[str | None] = mapped_column(String(64))
    in_coord_group: Mapped[bool] = mapped_column(Boolean, default=False)
    is_valid: Mapped[bool | None] = mapped_column(Boolean)
    # слово внутри имени собственного («Любовь Андреевна» для слова «любовь»): не считается, пока не отмечено ✓
    in_name: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # внутри любого имени собственного (персона, место, организация; прилагательное с заглавной не в начале предложения —
    # «Чёрное море»): не считается, когда в анализе отмечено «Имена собственные: не учитывать» (analytics.valid)
    in_propn: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    syntax_version: Mapped[str] = mapped_column(String(16))


class TokenRelation(Base):
    """Связь вхождения с другим словом предложения (§5.3, §5.6)."""

    __tablename__ = "token_relations"
    __table_args__ = (
        Index("ix_rel_entry_type", "entry_id", "rel_type", "related_lemma"),
        Index("ix_rel_dict_text", "dictionary_id", "text_id"),
        Index("ix_rel_text_id", "text_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    hit_id: Mapped[int] = mapped_column(ForeignKey("dictionary_hits.id", ondelete="CASCADE"), index=True)
    dictionary_id: Mapped[int] = mapped_column(Integer)
    entry_id: Mapped[int] = mapped_column(Integer)
    text_id: Mapped[int] = mapped_column(Integer)
    rel_type: Mapped[str] = mapped_column(String(32))
    direction: Mapped[str] = mapped_column(String(8))
    related_idx: Mapped[int] = mapped_column(SmallInteger)
    related_lemma: Mapped[str] = mapped_column(Text)
    related_upos: Mapped[str | None] = mapped_column(String(8))
    detail: Mapped[str | None] = mapped_column(Text)
    path: Mapped[str | None] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(16))
    scope: Mapped[str] = mapped_column(String(16))
    rule: Mapped[str | None] = mapped_column(String(32))
    confidence: Mapped[float] = mapped_column(Float, default=1.0)
    negated: Mapped[bool] = mapped_column(Boolean, default=False)


class TokenEdit(Base):
    """Ручная правка разбора слова (часть речи, главное слово, тип связи) на странице предложения.

    Привязана к тексту и номерам предложения и слова, а не к id строк: переживает точный разбор (ступень 2) и повторный
    разбор текста — после них правка накладывается заново (parse_edit.reapply), если слово на месте (та же форма).
    orig_* — что дал парсер (для «вернуть как было»)."""

    __tablename__ = "token_edits"
    __table_args__ = (UniqueConstraint("text_id", "sent_idx", "idx"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    text_id: Mapped[int] = mapped_column(ForeignKey("texts.id", ondelete="CASCADE"), index=True)
    sent_idx: Mapped[int] = mapped_column(Integer)
    idx: Mapped[int] = mapped_column(SmallInteger)
    form: Mapped[str] = mapped_column(Text)
    upos: Mapped[str] = mapped_column(String(8))
    head: Mapped[int] = mapped_column(SmallInteger)
    deprel: Mapped[str] = mapped_column(String(32))
    orig_upos: Mapped[str] = mapped_column(String(8))
    orig_head: Mapped[int] = mapped_column(SmallInteger)
    orig_deprel: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RelationOverride(Base):
    """Связь, убранная вручную на странице предложения: слова a и b не связаны (все типы связи, в обе стороны).
    Хранится по номерам слов в предложении, поэтому переживает пересчёт вхождений и точный разбор."""

    __tablename__ = "relation_overrides"
    __table_args__ = (UniqueConstraint("sentence_id", "a_idx", "b_idx"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sentence_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("sentences.id", ondelete="CASCADE"), index=True)
    a_idx: Mapped[int] = mapped_column(SmallInteger)  # a_idx < b_idx
    b_idx: Mapped[int] = mapped_column(SmallInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Entity(Base):
    """Упоминание имени собственного (NER, Natasha/Slovnet): персона, место, организация или иное название."""

    __tablename__ = "entities"
    __table_args__ = (Index("ix_entities_text_type", "text_id", "etype"), Index("ix_entities_norm", "norm"))

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    text_id: Mapped[int] = mapped_column(ForeignKey("texts.id", ondelete="CASCADE"))
    sentence_id: Mapped[int] = mapped_column(ForeignKey("sentences.id", ondelete="CASCADE"), index=True)
    etype: Mapped[str] = mapped_column(String(8))  # PER | LOC | ORG
    start_char: Mapped[int] = mapped_column(Integer)
    end_char: Mapped[int] = mapped_column(Integer)
    surface: Mapped[str] = mapped_column(Text)
    norm: Mapped[str] = mapped_column(Text)  # начальная форма: «Андрею Болконскому» → «Андрей Болконский»


class MentionSplit(Base):
    """Устойчивая привязка к вхождению. entity_id меняется при повторном извлечении."""
    __tablename__ = "mention_splits"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    group_id: Mapped[str] = mapped_column(String(32), index=True)
    text_id: Mapped[int] = mapped_column(ForeignKey("texts.id", ondelete="CASCADE"), index=True)
    entity_id: Mapped[int | None] = mapped_column(ForeignKey("entities.id", ondelete="SET NULL"), unique=True)
    sentence_idx: Mapped[int] = mapped_column(Integer)
    context: Mapped[str] = mapped_column(Text)
    start_char: Mapped[int] = mapped_column(Integer)
    end_char: Mapped[int] = mapped_column(Integer)
    original: Mapped[str] = mapped_column(Text)
    original_type: Mapped[str] = mapped_column(String(8))
    source: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    label: Mapped[str] = mapped_column(Text, index=True)
    etype: Mapped[str] = mapped_column(String(8))


class EntityOverride(Base):
    """Ручная правка имени: другой класс, слияние с другим именем (варианты одного героя) или скрытие ошибки."""

    __tablename__ = "entity_overrides"

    norm: Mapped[str] = mapped_column(Text, primary_key=True)
    etype: Mapped[str | None] = mapped_column(String(8))
    canonical: Mapped[str | None] = mapped_column(Text)
    hidden: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class EntityAlias(Base):
    """Вариант имени персонажа → каноническое имя; text_id — только в этом тексте (иначе во всех)."""

    __tablename__ = "entity_aliases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    norm: Mapped[str] = mapped_column(Text, index=True)
    canonical: Mapped[str] = mapped_column(Text)
    text_id: Mapped[int | None] = mapped_column(ForeignKey("texts.id", ondelete="CASCADE"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CustomMap(Base):
    """Изображение и разметка в схеме текущего пользователя."""

    __tablename__ = "custom_maps"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    title: Mapped[str] = mapped_column(String(120))
    mime: Mapped[str] = mapped_column(String(16))
    image: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    points: Mapped[list] = mapped_column(JSONB, default=list)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class ManualRule(Base):
    """Removing a text or its corpus membership drops the associated corrections."""
    __tablename__ = "manual_rules"
    __table_args__ = (ForeignKeyConstraint(
        ["corpus_id", "text_id"], ["corpus_texts.corpus_id", "corpus_texts.text_id"], ondelete="CASCADE"),)

    text_id: Mapped[int] = mapped_column(ForeignKey("texts.id", ondelete="CASCADE"), primary_key=True)
    scope: Mapped[str] = mapped_column(String(32), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    norm: Mapped[str] = mapped_column(Text, primary_key=True)
    corpus_id: Mapped[int | None] = mapped_column(Integer, index=True)
    map_id: Mapped[str | None] = mapped_column(ForeignKey("custom_maps.id", ondelete="CASCADE"), index=True)
    value: Mapped[dict] = mapped_column(JSONB)


class MapPin(Base):
    __tablename__ = "map_pins"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    map_id: Mapped[str] = mapped_column(ForeignKey("custom_maps.id", ondelete="CASCADE"))
    text_id: Mapped[int | None] = mapped_column(ForeignKey("texts.id", ondelete="CASCADE"), unique=True)
    corpus_id: Mapped[int | None] = mapped_column(ForeignKey("corpora.id", ondelete="CASCADE"), unique=True)


class EpochPin(Base):
    __tablename__ = "epoch_pins"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    year: Mapped[int] = mapped_column(Integer)
    layer: Mapped[int] = mapped_column(Integer)
    text_id: Mapped[int | None] = mapped_column(ForeignKey("texts.id", ondelete="CASCADE"), unique=True)
    corpus_id: Mapped[int | None] = mapped_column(ForeignKey("corpora.id", ondelete="CASCADE"), unique=True)


class Place(Base):
    """Координаты места для географической карты (ключ — начальная форма имени, как в entities.norm)."""

    __tablename__ = "places"

    norm: Mapped[str] = mapped_column(Text, primary_key=True)
    lat: Mapped[float | None] = mapped_column(Float)
    lon: Mapped[float | None] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(16), default="auto", server_default="auto")  # auto | manual | none
    label: Mapped[str | None] = mapped_column(Text)  # что нашлось в справочнике: «Москва, Россия»
    country: Mapped[str | None] = mapped_column(String(8))
    kind: Mapped[str | None] = mapped_column(String(16))  # вид, заданный пользователем (гора, река, вымышленное…)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class StopList(Base):
    """Свой список стоп-слов (встроенный хранится в файле app/data/stopwords_ru.txt)."""

    __tablename__ = "stopword_lists"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True)
    description: Mapped[str | None] = mapped_column(Text)
    words: Mapped[list] = mapped_column(JSONB, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))  # ingest | match
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)  # queued|running|done|error|cancelled
    params: Mapped[dict] = mapped_column(JSONB, default=dict)
    title: Mapped[str] = mapped_column(String(500), default="")
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    message: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # «пульс» обработчика: обновляется при каждом шаге; по нему находят задачи упавших обработчиков
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # скорость выполнения для оценки оставшегося времени: {"t", "p", "rate"} (см. services/jobs.set_progress)
    eta: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), nullable=True)


FEEDBACK_KINDS = {"error": "ошибка", "idea": "предложение", "question": "вопрос", "other": "другое"}
FEEDBACK_STATUSES = {"new": "новый", "seen": "прочитан", "done": "сделано"}
FEEDBACK_PRIORITIES = {"urgent": "срочно", "important": "важно", "normal": "обычно"}  # порядок — по убыванию срочности


class Feedback(Base):
    """Отзыв тестировщика: кнопка «Отзыв» на каждой странице (страница, на которой его оставили, сохраняется)."""

    __tablename__ = "feedback"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    author: Mapped[str | None] = mapped_column(String(100), default=_current_user)
    page: Mapped[str | None] = mapped_column(String(1000))
    kind: Mapped[str] = mapped_column(String(16), default="other")
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="new", server_default="new")
    reply: Mapped[str | None] = mapped_column(Text)  # заметка администратора
    priority: Mapped[str] = mapped_column(String(16), default="normal", server_default="normal")  # FEEDBACK_PRIORITIES
