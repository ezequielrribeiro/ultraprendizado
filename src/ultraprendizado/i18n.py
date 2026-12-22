"""Internacionalização da interface e dos prompts (pt-BR padrão, en-US).

As mensagens de origem (msgid) ficam em português do Brasil; o catálogo de cada
idioma fica em ``web/locales/<locale>.json``. Chaves ausentes caem no msgid.
"""

from __future__ import annotations

import json
from contextvars import ContextVar
from functools import cache
from pathlib import Path

LOCALES_DIR = Path(__file__).resolve().parent / "web" / "locales"
DEFAULT_LOCALE = "pt-BR"
SUPPORTED_LOCALES: dict[str, str] = {
    "pt-BR": "Português (Brasil)",
    "en-US": "English (USA)",
}
LOCALE_COOKIE = "ultraprendizado_lang"

_current_locale: ContextVar[str] = ContextVar("ultraprendizado_locale", default=DEFAULT_LOCALE)


@cache
def _catalog(locale: str) -> dict[str, str]:
    if locale == DEFAULT_LOCALE:
        return {}
    path = LOCALES_DIR / f"{locale}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(key): str(value) for key, value in data.items()}


def normalize_locale(value: str | None) -> str | None:
    """Converte variações (pt, pt-BR, en_US...) em um locale suportado."""
    if not value or not str(value).strip():
        return None
    raw = str(value).strip().replace("_", "-")
    if raw in SUPPORTED_LOCALES:
        return raw
    lowered = raw.lower()
    if lowered.startswith("pt"):
        return "pt-BR"
    if lowered.startswith("en"):
        return "en-US"
    return None


def locale_from_accept_language(header: str | None) -> str | None:
    """Escolhe o primeiro idioma suportado segundo pesos de Accept-Language."""
    if not header:
        return None
    candidates: list[tuple[float, int, str]] = []
    for index, part in enumerate(header.split(",")):
        bits = [bit.strip() for bit in part.split(";") if bit.strip()]
        if not bits:
            continue
        tag = bits[0]
        quality = 1.0
        for bit in bits[1:]:
            if bit.lower().startswith("q="):
                try:
                    quality = float(bit[2:])
                except ValueError:
                    quality = 0.0
        if quality > 0:
            candidates.append((-quality, index, tag))
    for _quality, _index, tag in sorted(candidates):
        locale = normalize_locale(tag)
        if locale:
            return locale
    return None


def resolve_locale(cookie: str | None, accept_language: str | None = None) -> str:
    return normalize_locale(cookie) or locale_from_accept_language(accept_language) or DEFAULT_LOCALE


def set_locale(locale: str | None):
    return _current_locale.set(normalize_locale(locale) or DEFAULT_LOCALE)


def reset_locale(token) -> None:
    _current_locale.reset(token)


def current_locale() -> str:
    return _current_locale.get()


def translate(msgid: str, locale: str | None = None, **params: object) -> str:
    """Traduz ``msgid`` para o locale atual (ou informado) e aplica parâmetros."""
    loc = normalize_locale(locale) or current_locale()
    text = msgid if loc == DEFAULT_LOCALE else _catalog(loc).get(msgid, msgid)
    for key, value in params.items():
        text = text.replace("{" + key + "}", str(value))
    return text


t = translate


__all__ = [
    "DEFAULT_LOCALE",
    "LOCALE_COOKIE",
    "SUPPORTED_LOCALES",
    "current_locale",
    "locale_from_accept_language",
    "normalize_locale",
    "reset_locale",
    "resolve_locale",
    "set_locale",
    "t",
    "translate",
]
