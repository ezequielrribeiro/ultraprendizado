"""Campos, validação e persistência do formulário da tela de configurações."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from .config import SECRET_ENV_ALIASES, Settings
from .i18n import t

SETTINGS_FIELD_NAMES: tuple[str, ...] = tuple(Settings.model_fields)
SECRET_FIELDS: tuple[str, ...] = tuple(SECRET_ENV_ALIASES)
BOOL_FIELDS: frozenset[str] = frozenset({"knowledge_in_llm"})
OPTIONAL_STR_FIELDS: frozenset[str] = frozenset({"llm_model", "llm_base_url", "gemini_api_key", "llm_api_key"})

FIELD_LABELS: dict[str, str] = {
    "host": "Host",
    "port": "Porta",
    "data_dir": "Pasta de dados",
    "llm_provider": "Provedor de IA",
    "llm_model": "Modelo de IA",
    "llm_base_url": "URL base da IA",
    "gemini_api_key": "Chave do Gemini",
    "llm_api_key": "Chave da API (LLM)",
    "llm_timeout_seconds": "Timeout da IA (s)",
    "max_material_chars": "Limite de caracteres do material",
    "max_upload_mb": "Limite de upload (MB)",
    "task_ttl_days": "Validade das tarefas (dias)",
    "embedding_provider": "Provedor de embeddings",
    "embedding_model": "Modelo de embeddings",
    "embedding_device": "Dispositivo dos embeddings",
    "knowledge_chunk_size": "Tamanho do chunk",
    "knowledge_chunk_overlap": "Sobreposição do chunk",
    "knowledge_top_k": "Trechos por busca (top-k)",
    "knowledge_max_context_chars": "Máximo de contexto (caracteres)",
    "knowledge_in_llm": "Usar base de conhecimento na IA",
}

RESTART_FIELDS: tuple[str, ...] = ("host", "port", "data_dir")

_INT_RANGES: dict[str, tuple[int, int | None]] = {
    "port": (1, 65535),
    "max_material_chars": (1000, 1_000_000),
    "max_upload_mb": (1, 500),
    "task_ttl_days": (1, 365),
    "knowledge_chunk_size": (80, 10_000),
    "knowledge_top_k": (1, 50),
    "knowledge_max_context_chars": (500, 100_000),
}


class SettingsFormError(ValueError):
    """Erros de validação do formulário de configurações."""

    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("; ".join(errors))


def env_keys_for(field: str) -> tuple[str, ...]:
    return SECRET_ENV_ALIASES.get(field, (f"ULTRAPRENDIZADO_{field.upper()}",))


def display_values(settings: Settings) -> dict[str, str]:
    """Valores exibidos no formulário (segredos nunca são expostos)."""
    values: dict[str, str] = {}
    for field in SETTINGS_FIELD_NAMES:
        if field in SECRET_FIELDS:
            values[field] = ""
            continue
        value = getattr(settings, field)
        if isinstance(value, bool):
            values[field] = "true" if value else "false"
        elif value is None:
            values[field] = ""
        else:
            values[field] = str(value)
    return values


def has_secret(settings: Settings, field: str) -> bool:
    value = getattr(settings, field, None)
    return bool(value and str(value).strip())


def overridden_fields() -> list[str]:
    """Campos cujas variáveis de ambiente do sistema têm precedência sobre o .env."""
    result: list[str] = []
    for field in SETTINGS_FIELD_NAMES:
        if any(key in os.environ for key in env_keys_for(field)):
            result.append(field)
    return result


def _normalize_for_settings(field: str, value: str) -> Any:
    if field in BOOL_FIELDS:
        lowered = value.strip().lower()
        if lowered in ("1", "true", "on", "yes", "sim"):
            return True
        if lowered in ("0", "false", "off", "no", "nao", "não", ""):
            return False
        return value
    if field in OPTIONAL_STR_FIELDS:
        stripped = value.strip()
        return stripped or None
    if field in SECRET_FIELDS or field in ("host", "embedding_model", "embedding_device"):
        return value.strip()
    return value.strip() if isinstance(value, str) else value


def parse_settings_form(form: Mapping[str, Any], current: Settings) -> tuple[Settings, dict[str, str]]:
    """Valida o formulário e devolve ``(settings_validado, updates_para_.env)``."""
    current_display = display_values(current)
    raw: dict[str, Any] = {}
    secret_updates: dict[str, str] = {}
    for field in SETTINGS_FIELD_NAMES:
        if field in SECRET_FIELDS:
            submitted = str(form.get(field) or "").strip()
            remove = bool(form.get(f"remove_{field}"))
            if remove:
                raw[field] = None
                secret_updates[field] = ""
            elif submitted:
                raw[field] = submitted
                secret_updates[field] = submitted
            else:
                raw[field] = getattr(current, field, None)
            continue
        if field in BOOL_FIELDS:
            raw[field] = _normalize_for_settings(field, str(form[field])) if field in form else False
            continue
        value = str(form[field]) if field in form else current_display.get(field, "")
        raw[field] = _normalize_for_settings(field, value)

    errors: list[str] = []
    try:
        candidate = Settings(_env_file=None, **raw)
    except ValidationError as exc:
        for error in exc.errors():
            loc = error.get("loc") or ("configuração",)
            field = str(loc[0])
            label = t(FIELD_LABELS.get(field, field))
            errors.append(f"{label}: {error.get('msg', t('valor inválido'))}")
        raise SettingsFormError(errors) from exc

    if not candidate.host.strip():
        errors.append(t("Host: informe um endereço de escuta (ex.: 127.0.0.1)."))
    if not str(candidate.data_dir).strip():
        errors.append(t("Pasta de dados: informe um caminho."))
    if not candidate.embedding_model.strip():
        errors.append(t("Modelo de embeddings: informe um nome de modelo."))
    if not candidate.embedding_device.strip():
        errors.append(t("Dispositivo dos embeddings: informe um valor (ex.: cpu)."))
    for field, (minimum, maximum) in _INT_RANGES.items():
        value = getattr(candidate, field)
        if value < minimum or (maximum is not None and value > maximum):
            upper = t(" e {max}", max=maximum) if maximum is not None else ""
            errors.append(
                t(
                    "{label}: deve estar entre {min}{upper}.",
                    label=t(FIELD_LABELS.get(field, field)),
                    min=minimum,
                    upper=upper,
                )
            )
    if not 0 <= candidate.knowledge_chunk_overlap <= candidate.knowledge_chunk_size // 2:
        errors.append(
            t("Sobreposição do chunk: não pode ser negativa e deve ser no máximo metade do tamanho do chunk.")
        )
    if not 0 < candidate.llm_timeout_seconds <= 3600:
        errors.append(t("Timeout da IA (s): deve ser maior que 0 e no máximo 3600."))
    if errors:
        raise SettingsFormError(errors)

    updates: dict[str, str] = {}
    for field in SETTINGS_FIELD_NAMES:
        if field in SECRET_FIELDS:
            if field in secret_updates:
                updates[env_keys_for(field)[0]] = secret_updates[field]
            continue
        value = getattr(candidate, field)
        if isinstance(value, bool):
            updates[env_keys_for(field)[0]] = "true" if value else "false"
        elif value is None:
            updates[env_keys_for(field)[0]] = ""
        else:
            updates[env_keys_for(field)[0]] = str(value)
    return candidate, updates


__all__ = [
    "BOOL_FIELDS",
    "FIELD_LABELS",
    "RESTART_FIELDS",
    "SECRET_FIELDS",
    "SettingsFormError",
    "display_values",
    "env_keys_for",
    "has_secret",
    "overridden_fields",
    "parse_settings_form",
]
