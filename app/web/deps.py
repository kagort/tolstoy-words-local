"""Общие вещи для веб-слоя: шаблоны, вход, сообщения."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlencode

from fastapi import Request
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from app import __version__
from app.config import settings
from app.nlp.morph import POS_LABELS, pos_label
from app.nlp.syntax import REL_LABELS, ROLE_LABELS, SENT_TYPE_LABELS, rel_label_ud, role_label_ud

from app.services.labels import SOURCE_TYPES

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

STATUS_LABELS = {
    "uploaded": "загружен", "queued": "в очереди", "processing": "разбирается", "ready": "готов", "error": "ошибка",
    "running": "выполняется", "done": "готово", "cancelled": "отменена", "deleting": "удаляется",
}
SCOPE_LABELS = {"direct": "прямая связь", "shared": "общий член ряда", "uncertain": "спорно", "private": "частный"}


def _qs(request: Request, **changes) -> str:
    # повторяющиеся параметры (authors=…&authors=…, texts, words) сохраняются все — dict() оставил бы последний
    params = [(k, v) for k, v in request.query_params.multi_items() if k not in changes]
    params += [(k, v) for k, v in changes.items() if v is not None and v != ""]
    return "?" + urlencode(params)


def conc_filters(qp, entry_id: int | None, words: list[int] | None) -> dict:
    """Фильтры конкорданса из адреса — одни и те же для таблицы, выгрузок, «ключевых слов контекстов» и портрета."""
    window = qp.get("window") or ""
    return {"entry_id": entry_id, "entry_ids": words, "role": qp.get("role") or None,
            "rel_type": qp.get("rel_type") or None, "related_lemma": qp.get("related") or None,
            "near": qp.get("near") or None, "window": int(window) if window.isdigit() else 3,
            "phrase": qp.get("phrase") or None, "phrase_any_order": bool(qp.get("phrase_any")),
            "names_only": bool(qp.get("names")), "include_invalid": bool(qp.get("invalid"))}


def _asset_version(filename: str | None = None) -> str:
    """Метка версии для /static/app.js и app.css: меняется при любом изменении файлов,
    поэтому браузер после обновления программы не берёт старые скрипты из кэша."""
    import hashlib

    h = hashlib.md5(__version__.encode())
    files = (filename,) if filename else (
        "app.js", "app.css", "access.css", "v2.css", "fonts.css", "charts_v2.js", "dash_v2.js",
        "guest-preview.css", "guest-preview.mjs", "guest-rules.mjs", "guest-session.mjs",
    )
    for name in files:
        f = TEMPLATES_DIR.parent / "static" / name
        if f.exists():
            h.update(f.read_bytes())
    return h.hexdigest()[:10]


# Линейные значки для кнопок и ссылок (вместо эмодзи): тот же стиль, что у значков бокового меню (base_v2.html).
ICONS = {
    "tree": "M12 3v5M5 14v-2a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v2M12 10v4M4 14h2v4H4zM11 14h2v4h-2zM18 14h2v4h-2zM10 3h4v3h-4z",
    "trash": "M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3",
    "chart": "M4 20V10M10 20V4M16 20v-7M22 20H2",
    "report": "M9 3h6v3H9zM7 4.5H5V21h14V4.5h-2M8 11h8M8 15h6",
    "book": "M5 4h11a3 3 0 0 1 3 3v13H8a3 3 0 0 1-3-3zM5 17a3 3 0 0 1 3-3h11",
    "folder": "M3 6h6l2 2h10v11H3zM3 10h18",
    "download": "M12 4v11M7 10l5 5 5-5M5 20h14",
    "print": "M7 9V3h10v6M7 17H4v-7h16v7h-3M7 14h10v7H7z",
    "sprout": "M12 21v-9M12 12c0-4 3-6.5 7.5-6.5 0 4-3 6.5-7.5 6.5zM12 14.5c0-3-2.2-5.5-6.5-5.5 0 3 2.2 5.5 6.5 5.5z",
    "tag": "M3 12V4h8l10 10-8 8zM7.5 8.5h.01",
    "filter": "M3 5h18l-7 8v6l-4 2v-8z",
}


def icon(name: str, title: str = "") -> Markup:
    """SVG-значок 1em в цвет текста; title — подсказка (иначе значок скрыт от экранного чтения)."""
    d = ICONS.get(name, "")
    a11y = f'role="img" aria-label="{title}"' if title else 'aria-hidden="true"'
    return Markup(f'<svg class="ic" viewBox="0 0 24 24" {a11y}><path d="{d}" fill="none" stroke="currentColor" '
                  'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>')


UI_MODES = ("v2", "classic")


def ui_mode(request: Request | None) -> str:
    """Какой интерфейс показывать: выбор пользователя (cookie qv_ui), иначе настройка UI_DEFAULT."""
    choice = request.cookies.get("qv_ui") if request is not None else None
    if choice in UI_MODES:
        return choice
    return settings.ui_default if settings.ui_default in UI_MODES else "v2"


templates.env.globals.update(
    asset_version=_asset_version(),
    file_version=_asset_version,
    ui_mode=ui_mode,
    icon=icon,
    site_title=settings.site_title,
    app_version=__version__,
    ROLE_LABELS=ROLE_LABELS,
    REL_LABELS=REL_LABELS,
    POS_LABELS=POS_LABELS,
    SOURCE_TYPES=SOURCE_TYPES,
    STATUS_LABELS=STATUS_LABELS,
    SCOPE_LABELS=SCOPE_LABELS,
    SENT_TYPE_LABELS=SENT_TYPE_LABELS,
    qs=_qs,
    pos_label=pos_label,
    role_label=role_label_ud,
    rel_label=rel_label_ud,
    term=lambda tid: Markup(_term_html(tid)),
    owner_note=lambda *a, **k: owner_note(*a, **k),
)


def _term_html(tid: str) -> str:
    from app.services.help import term_html

    return term_html(tid)


def flash(request: Request, message: str, kind: str = "info") -> None:
    request.session.setdefault("flash", []).append({"message": message, "kind": kind})


def pop_flash(request: Request) -> list[dict]:
    return request.session.pop("flash", [])


def _feedback_new() -> int:
    """Число новых отзывов — для счётчика в меню (ошибка базы не должна ломать страницу)."""
    try:
        from sqlalchemy import func, select

        from app.db import SessionLocal
        from app.models import Feedback

        with SessionLocal() as s:
            return int(s.scalar(select(func.count()).select_from(Feedback).where(Feedback.status == "new")) or 0)
    except Exception:  # noqa: BLE001
        return 0


def owner_note(obj, user: str | None, what: str = "Этот текст загрузил(а)") -> str:
    """Предупреждение для подтверждения удаления, если данные загрузил другой человек (по имени при входе).
    Без кавычек — подставляется в confirm('…')."""
    by = getattr(obj, "created_by", None)
    if not by or (user and by.strip().lower() == user.strip().lower()):
        return ""
    when = obj.created_at.strftime("%d.%m.%Y") if getattr(obj, "created_at", None) else ""
    name = by.replace("'", "").replace('"', "").replace("\\", "")
    return f"{what} другой человек: {name}{', ' + when if when else ''}. "


def render(request: Request, name: str, **ctx):
    ctx.setdefault("user", request.session.get("user"))
    ctx.setdefault("workspace_guest", getattr(request.state, "workspace_guest", False) and not ctx.get("guest_mode"))
    ctx.setdefault("admin", is_admin(request))
    if ctx["admin"]:
        ctx.setdefault("feedback_new", _feedback_new())
    ctx.setdefault("guest_limit", request.session.pop("guest_limit", ""))
    ctx["flashes"] = pop_flash(request)
    ctx["request"] = request
    return templates.TemplateResponse(request, name, ctx)


def current_user(request: Request) -> str | None:
    return request.session.get("user")


def is_admin(request: Request) -> bool:
    user = current_user(request)
    return bool(user and user == settings.admin_username)
