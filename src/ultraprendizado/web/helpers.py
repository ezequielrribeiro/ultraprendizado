"""Filtros, constantes e helpers puros usados pelos templates e pelas rotas web."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from markdown_it import MarkdownIt
from markupsafe import Markup

from .. import __version__
from ..core.models import (
    CLASSIFIABLE_ERRORS,
    ERROR_TYPE_LABELS,
    NOTE_KIND_LABELS,
    SOURCE_KIND_LABELS,
    CourseStatus,
    DocKind,
    ErrorType,
    ItemType,
    ModuleStatus,
    NoteKind,
    StudyItem,
    StudyMode,
    TaskKind,
)
from ..core.progress import is_due
from ..core.storage import Storage
from ..i18n import SUPPORTED_LOCALES, current_locale, t, translate

BASE_DIR = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = BASE_DIR / "web" / "templates"
STATIC_DIR = BASE_DIR / "web" / "static"

MODE_LABELS = {StudyMode.SKILL: "Habilidade prática", StudyMode.EXAM: "Exame / concurso"}
MODE_SHORT = {StudyMode.SKILL: "Skill", StudyMode.EXAM: "Exam"}
ITEM_TYPE_LABELS = {
    ItemType.CHALLENGE: "Desafio prático",
    ItemType.FEYNMAN: "Feynman",
    ItemType.QUESTION: "Questão",
    ItemType.FLASHCARD: "Flashcard",
}
MODULE_STATUS_LABELS = {
    ModuleStatus.LOCKED: "Bloqueado",
    ModuleStatus.TODO: "A fazer",
    ModuleStatus.IN_PROGRESS: "Em andamento",
    ModuleStatus.DONE: "Concluído",
}
ERROR_LABELS = {key.value: label for key, label in ERROR_TYPE_LABELS.items()}
ERROR_LABELS[ErrorType.NONE.value] = "Sem erro"
COURSE_STATUS_LABELS = {CourseStatus.ACTIVE: "Ativo", CourseStatus.ARCHIVED: "Arquivado"}
TASK_KIND_TITLES = {
    TaskKind.COURSE_DRAFT: "Gerar curso (tema ou material)",
    TaskKind.GUIDE: "Gerar guia enxuto",
    TaskKind.EVALUATION: "Avaliar resposta",
    TaskKind.ASK: "Responder consulta com a base de conhecimento",
}
TASK_KIND_LABELS = {
    TaskKind.COURSE_DRAFT: "curso",
    TaskKind.GUIDE: "guia",
    TaskKind.EVALUATION: "avaliação",
    TaskKind.ASK: "consulta",
}
DOC_KIND_LABELS = {DocKind.FONTE: "Fontes", DocKind.NOTA: "Notas"}

# ---------------------------------------------------------------------------
# Filtros e helpers de template
# ---------------------------------------------------------------------------


_MARKDOWN = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False}).enable("table")
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
WILDCARD_HOSTS = frozenset({"0.0.0.0", "::", ""})


def _markdown(text: str | None) -> Markup:
    return Markup(_MARKDOWN.render(text or ""))


def _request_hostname(host_header: str | None) -> str:
    value = (host_header or "").strip().lower()
    if not value:
        return ""
    if value.startswith("["):
        end = value.find("]")
        return value[1:end] if end != -1 else value
    if value.count(":") > 1:
        return value
    return value.split(":", 1)[0]


def _fmt_dt(value: Any, fmt: str | None = None) -> str:
    if value in (None, ""):
        return "—"
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return value
    english = current_locale() == "en-US"
    if fmt is None:
        fmt = "%m/%d/%Y %H:%M" if english else "%d/%m/%Y %H:%M"
    if isinstance(value, datetime):
        return value.strftime(fmt)
    if isinstance(value, date):
        return value.strftime("%m/%d/%Y" if english else "%d/%m/%Y")
    return str(value)


def _fmt_date(value: Any) -> str:
    return _fmt_dt(value)


def _pct(value: Any) -> str:
    try:
        return f"{float(value) * 100:.0f}%"
    except (TypeError, ValueError):
        return "0%"


def _clock(seconds: Any) -> str:
    try:
        total = max(0, int(round(float(seconds))))
    except (TypeError, ValueError):
        return "00:00"
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _duration(seconds: Any) -> str:
    try:
        total = max(0, int(round(float(seconds))))
    except (TypeError, ValueError):
        return "—"
    if total < 60:
        return f"{total}s"
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return f"{minutes}m {secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


def _make_templates() -> Jinja2Templates:
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    env = templates.env
    env.filters["markdown"] = _markdown
    env.filters["dt"] = _fmt_dt
    env.filters["datebr"] = _fmt_date
    env.filters["pct"] = _pct
    env.filters["clock"] = _clock
    env.filters["duration"] = _duration
    env.globals.update(
        mode_labels=MODE_LABELS,
        mode_short=MODE_SHORT,
        item_type_labels=ITEM_TYPE_LABELS,
        module_status_labels=MODULE_STATUS_LABELS,
        error_labels=ERROR_LABELS,
        course_status_labels=COURSE_STATUS_LABELS,
        classifiable_errors=CLASSIFIABLE_ERRORS,
        source_kind_labels=SOURCE_KIND_LABELS,
        note_kind_labels=NOTE_KIND_LABELS,
        note_kinds=list(NoteKind),
        doc_kind_labels=DOC_KIND_LABELS,
        app_name="ultraprendizado",
        app_version=__version__,
        t=translate,
        available_locales=list(SUPPORTED_LOCALES.items()),
    )
    return templates


def _redirect(url: str, *, notice: str | None = None, error: str | None = None) -> RedirectResponse:
    params = {key: value for key, value in (("notice", notice), ("error", error)) if value}
    if params:
        url = f"{url}{'&' if '?' in url else '?'}{urlencode(params)}"
    return RedirectResponse(url=url, status_code=303)


def _session_item_state(item: StudyItem, today: date) -> tuple[str, str]:
    """Rótulo e classe CSS do estado de um item na lista do módulo."""
    if item.attempts == 0:
        return t("Novo"), "new"
    if is_due(item, today):
        overdue = (today - item.srs.due_date).days if item.srs.due_date else 0
        return (t("Vencido") if overdue > 0 else t("Vence hoje")), "due"
    if item.srs.reps >= 1 and item.srs.due_date is not None:
        date_fmt = "%m/%d" if current_locale() == "en-US" else "%d/%m"
        return t("Em dia · revisa em {date}", date=item.srs.due_date.strftime(date_fmt)), "ok"
    return t("Errou recentemente · revisa amanhã"), "warn"


def _parse_int(value: Any) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _parse_tags(raw: str | None) -> list[str]:
    parts = [part.strip() for part in (raw or "").replace("\n", ",").replace(";", ",").split(",")]
    seen: set[str] = set()
    tags: list[str] = []
    for part in parts:
        key = part.casefold()
        if part and key not in seen:
            seen.add(key)
            tags.append(part)
    return tags


def _parse_id_list(raw: str | None) -> list[str]:
    return [part.strip() for part in (raw or "").replace("\n", ",").split(",") if part.strip()]


def _knowledge_search_url(course_id: str, q: str = "", *, tipo: str = "", modulo: str = "", consulta: str = "") -> str:
    params = {
        key: value for key, value in (("q", q), ("tipo", tipo), ("modulo", modulo), ("consulta", consulta)) if value
    }
    base = f"/cursos/{course_id}/conhecimento/busca"
    return f"{base}?{urlencode(params)}" if params else base


def _read_guide_provenance(storage: Storage, course_id: str, module_id: str) -> list[dict[str, Any]]:
    path = storage.module_dir(course_id, module_id) / "guia-enxuto.fontes.json"
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        fontes = data.get("fontes") if isinstance(data, dict) else None
        return [item for item in fontes if isinstance(item, dict)] if isinstance(fontes, list) else []
    except (OSError, ValueError):
        return []


def _parse_float(value: Any) -> float | None:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None
