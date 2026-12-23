"""Settings (.env) and backup routes."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, Response

from ...config import load_settings
from ...envfile import write_env_file
from ...i18n import (
    t,
)
from ...settings_form import (
    FIELD_LABELS,
    SECRET_FIELDS,
    SETTINGS_FIELD_NAMES,
    SettingsFormError,
    display_values,
    parse_settings_form,
)
from ..helpers import (
    _redirect,
)
from ..services import AppServices, data_dir_key


def register_settings_routes(app: FastAPI, s: AppServices) -> None:
    # -- Configurações (.env) ----------------------------------------------

    @app.get("/configuracoes", response_class=HTMLResponse)
    def settings_page(request: Request):
        return s.templates.TemplateResponse(request, "settings.html", s.settings_context(request))

    @app.post("/configuracoes", response_class=HTMLResponse)
    async def settings_save(request: Request):
        if s.env_path is None:
            message = t("Esta instância não está associada a um arquivo .env; não é possível salvar.")
            return s.templates.TemplateResponse(
                request,
                "settings.html",
                s.settings_context(request, form_error=message),
                status_code=400,
            )
        form = await request.form()
        try:
            _candidate, updates = parse_settings_form(form, s.settings)
        except SettingsFormError as exc:
            submitted = display_values(s.settings)
            for field in SETTINGS_FIELD_NAMES:
                if field in SECRET_FIELDS:
                    submitted[field] = ""
                elif field in form:
                    submitted[field] = str(form[field])
                elif field == "knowledge_in_llm":
                    submitted[field] = "false"
            return s.templates.TemplateResponse(
                request,
                "settings.html",
                s.settings_context(request, values=submitted, form_error=str(exc)),
                status_code=400,
            )
        try:
            write_env_file(s.env_path, updates)
        except OSError as exc:
            message = t("Não foi possível gravar {path}: {error}", path=s.env_path, error=exc)
            return s.templates.TemplateResponse(
                request,
                "settings.html",
                s.settings_context(request, form_error=message),
                status_code=400,
            )
        old_settings = s.settings
        new_settings = load_settings(s.env_path)
        s.apply_settings(new_settings)
        request.app.state.settings = new_settings

        restart_labels: list[str] = []
        if old_settings.host != new_settings.host:
            restart_labels.append(t(FIELD_LABELS.get("host", "host")))
        if old_settings.port != new_settings.port:
            restart_labels.append(t(FIELD_LABELS.get("port", "porta")))
        if data_dir_key(old_settings.data_dir) != data_dir_key(new_settings.data_dir):
            restart_labels.append(t(FIELD_LABELS.get("data_dir", "pasta de dados")))

        notices = [t("Configurações salvas.")]
        if restart_labels:
            notices.append(
                t("Reinicie o servidor para aplicar: {labels}.", labels=", ".join(restart_labels))
            )
        embeddings_changed = (
            old_settings.embedding_provider != new_settings.embedding_provider
            or old_settings.embedding_model != new_settings.embedding_model
            or old_settings.embedding_device != new_settings.embedding_device
        )
        if embeddings_changed:
            notices.append(t("Se o modelo de embeddings mudou, reindexe a base de conhecimento dos cursos."))
        return _redirect("/configuracoes", notice=" ".join(notices))

    # -- Backup -------------------------------------------------------------

    @app.get("/export")
    def export_backup():
        data = s.storage.export_zip()
        filename = f"ultraprendizado-backup-{s.study.now().strftime('%Y%m%d-%H%M%S')}.zip"
        return Response(
            content=data,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
