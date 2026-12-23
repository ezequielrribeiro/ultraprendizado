"""Shared language route."""

from __future__ import annotations

from fastapi import FastAPI, Form
from fastapi.responses import RedirectResponse

from ...i18n import (
    DEFAULT_LOCALE,
    LOCALE_COOKIE,
    normalize_locale,
)
from ..services import AppServices


def register_common_routes(app: FastAPI, s: AppServices) -> None:
    @app.post("/idioma")
    def set_language(lang: str = Form(DEFAULT_LOCALE), next: str = Form("/")):
        locale = normalize_locale(lang) or DEFAULT_LOCALE
        target = next if next.startswith("/") and not next.startswith("//") else "/"
        response = RedirectResponse(url=target, status_code=303)
        response.set_cookie(
            LOCALE_COOKIE,
            locale,
            max_age=365 * 24 * 60 * 60,
            path="/",
            httponly=True,
            samesite="lax",
        )
        return response
