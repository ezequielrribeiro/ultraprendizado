"""Extração e validação de respostas estruturadas (JSON) produzidas por LLMs."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, ValidationError

from ..core.models import AnswerDraft, CourseDraft, Evaluation, GuideDraft, TaskKind

RESPONSE_MODELS: dict[TaskKind, type[BaseModel]] = {
    TaskKind.COURSE_DRAFT: CourseDraft,
    TaskKind.GUIDE: GuideDraft,
    TaskKind.EVALUATION: Evaluation,
    TaskKind.ASK: AnswerDraft,
}


class ResponseFormatError(Exception):
    """A resposta colada/gerada não contém JSON válido ou não respeita o schema."""


def describe_validation_error(exc: ValidationError, limit: int = 5) -> str:
    parts: list[str] = []
    errors = exc.errors()
    for err in errors[:limit]:
        loc = ".".join(str(p) for p in err.get("loc", ())) or "raiz"
        message = str(err.get("msg", "valor inválido")).removeprefix("Value error, ")
        parts.append(f"{loc}: {message}")
    total = len(errors)
    if total > limit:
        parts.append(f"... e mais {total - limit} erro(s)")
    return "; ".join(parts)


def extract_json_object(text: str) -> dict[str, Any]:
    """Encontra o primeiro objeto JSON válido no texto (tolera cercas ```json e texto ao redor)."""
    if not isinstance(text, str) or not text.strip():
        raise ResponseFormatError("a resposta está vazia; cole o objeto JSON retornado pela IA")
    cleaned = text.replace("\ufeff", "").strip()
    decoder = json.JSONDecoder()
    position = 0
    last_error: str | None = None
    while True:
        start = cleaned.find("{", position)
        if start == -1:
            break
        try:
            candidate, _ = decoder.raw_decode(cleaned[start:])
        except json.JSONDecodeError as exc:
            last_error = exc.msg
            position = start + 1
            continue
        if isinstance(candidate, dict):
            return candidate
        position = start + 1
    detail = f" (último erro de sintaxe: {last_error})" if last_error else ""
    raise ResponseFormatError(
        f"não foi possível encontrar um objeto JSON válido na resposta{detail}. Cole apenas o JSON retornado pela IA."
    )


def validate_response(
    kind: TaskKind | str,
    text: str,
    *,
    allowed_refs: set[str] | None = None,
) -> CourseDraft | GuideDraft | Evaluation | AnswerDraft:
    task_kind = kind if isinstance(kind, TaskKind) else TaskKind(kind)
    model = RESPONSE_MODELS[task_kind]
    raw = extract_json_object(text)
    try:
        parsed = model.model_validate(raw)
    except ValidationError as exc:
        raise ResponseFormatError(f"a resposta não segue o formato esperado: {describe_validation_error(exc)}") from exc
    if task_kind == TaskKind.ASK and allowed_refs is not None:
        assert isinstance(parsed, AnswerDraft)
        unknown = [ref for ref in parsed.cited_refs if ref not in allowed_refs]
        if unknown:
            allowed = ", ".join(sorted(allowed_refs)) or "nenhum"
            raise ResponseFormatError(
                f"cited_refs contém referências que não foram fornecidas: {', '.join(unknown)}. "
                f"Use apenas os rótulos presentes nos trechos ({allowed})."
            )
    return parsed  # type: ignore[return-value]


def parse_structured(kind: TaskKind | str, text: str) -> CourseDraft | GuideDraft | Evaluation | AnswerDraft:
    """Alias semântico para ``validate_response``."""
    return validate_response(kind, text)
