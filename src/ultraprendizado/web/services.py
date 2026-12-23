"""Serviços compartilhados pelas rotas web (estado mutável da instância)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.templating import Jinja2Templates

from ..config import Settings
from ..core.exam import ExamService
from ..core.knowledge.embeddings import build_embedding_provider
from ..core.knowledge.service import KnowledgeError, KnowledgeService
from ..core.models import Task, TaskKind, is_valid_course_id, is_valid_module_id
from ..core.storage import Storage, StorageError
from ..core.study import StudyService
from ..i18n import current_locale, t
from ..llm.base import ProviderConfigError
from ..llm.providers import build_provider
from ..llm.tasks import TaskService
from ..settings_form import FIELD_LABELS, display_values, has_secret, overridden_fields
from .helpers import TASK_KIND_LABELS, TASK_KIND_TITLES


def data_dir_key(value: Any) -> str:
    try:
        return str(Path(value).expanduser().resolve())
    except OSError:  # pragma: no cover - caminho inválido
        return str(value)


@dataclass
class AppServices:
    settings: Settings
    env_path: Path | None
    storage: Storage
    study: StudyService
    exam: ExamService
    knowledge: KnowledgeService
    tasks: TaskService
    templates: Jinja2Templates

    def ctx(self, request: Request, **extra: Any) -> dict[str, Any]:
        data: dict[str, Any] = {
            "request": request,
            "notice": request.query_params.get("notice"),
            "error": request.query_params.get("error"),
            "provider_name": getattr(self.tasks.provider, "name", "manual"),
            "ai_available": self.tasks.provider is not None and self.tasks.provider.name != "manual",
            "lang": current_locale(),
        }
        data.update(extra)
        roadmap = data.get("roadmap")
        if roadmap is not None and "module_titles" not in data:
            data["module_titles"] = {module.id: module.title for module in roadmap.modules}
        return data

    def error_page(self, request: Request, message: str, status_code: int = 400, title: str | None = None):
        if title is None:
            title = t("Não foi possível concluir")
        return self.templates.TemplateResponse(
            request, "error.html", self.ctx(request, title=title, message=message), status_code=status_code
        )

    def kb_available(self, course_id: str) -> bool:
        try:
            return self.knowledge.has_indexed_content(course_id)
        except (StorageError, KnowledgeError):
            return False

    def task_context(
        self,
        request: Request,
        task: Task,
        *,
        response_text: str | None = None,
        form_error: str | None = None,
    ) -> dict[str, Any]:
        payload = task.payload or {}
        cid = payload.get("course_id") if is_valid_course_id(str(payload.get("course_id", ""))) else None
        mid = payload.get("module_id") if is_valid_module_id(str(payload.get("module_id", ""))) else None
        if task.kind == TaskKind.EVALUATION and cid and mid:
            back_url = f"/sessao/{cid}/{mid}"
        elif cid and mid:
            back_url = f"/cursos/{cid}/modulos/{mid}"
        elif task.kind == TaskKind.COURSE_DRAFT:
            back_url = "/novo"
        else:
            back_url = "/"
        truncated = bool(payload.get("material_truncated"))
        material_chars = len(payload.get("material_text") or "") if task.kind == TaskKind.COURSE_DRAFT else 0
        return self.ctx(
            request,
            task=task,
            kind_title=t(TASK_KIND_TITLES[task.kind]),
            kind_label=t(TASK_KIND_LABELS[task.kind]),
            response_text=response_text if response_text is not None else (task.draft_response or ""),
            form_error=form_error,
            back_url=back_url,
            material_truncated=truncated,
            material_chars=material_chars,
            max_material_chars=self.settings.max_material_chars,
        )

    def apply_settings(self, new_settings: Settings) -> None:
        """Aplica em memória os valores salvos no .env (host/porta/data_dir pedem reinício)."""
        self.settings = new_settings
        try:
            provider = build_provider(new_settings)
            provider_error = None
        except ProviderConfigError as exc:
            provider = None
            provider_error = t(
                "IA não configurada ({error}). Use o modo manual: copie o prompt e cole a resposta.", error=exc
            )
        self.tasks.provider = provider
        self.tasks.provider_error = provider_error
        self.tasks.ttl_days = new_settings.task_ttl_days
        self.knowledge.embedder = build_embedding_provider(new_settings)
        self.knowledge.chunk_size = max(80, int(new_settings.knowledge_chunk_size))
        self.knowledge.chunk_overlap = max(
            0, min(int(new_settings.knowledge_chunk_overlap), self.knowledge.chunk_size // 2)
        )
        self.knowledge.top_k = max(1, int(new_settings.knowledge_top_k))
        self.knowledge.max_context_chars = max(500, int(new_settings.knowledge_max_context_chars))
        self.knowledge.max_upload_mb = max(1, int(new_settings.max_upload_mb))

    def settings_context(
        self,
        request: Request,
        *,
        values: dict[str, str] | None = None,
        form_error: str | None = None,
    ) -> dict[str, Any]:
        overrides = overridden_fields()
        return self.ctx(
            request,
            env_file=str(self.env_path) if self.env_path is not None else None,
            env_file_exists=bool(self.env_path is not None and self.env_path.exists()),
            config_locked=self.env_path is None,
            values=values if values is not None else display_values(self.settings),
            env_override_labels=[t(FIELD_LABELS.get(field, field)) for field in overrides],
            has_gemini_key=has_secret(self.settings, "gemini_api_key"),
            has_llm_key=has_secret(self.settings, "llm_api_key"),
            data_dir_display=data_dir_key(self.settings.data_dir),
            provider_error=self.tasks.provider_error,
            form_error=form_error,
        )
