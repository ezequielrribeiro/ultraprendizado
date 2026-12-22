"""Orquestração das tarefas de IA: execução inline via API ou Manual Bridge persistido."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

from ..core.ingest import apply_course_draft
from ..core.knowledge.service import KnowledgeService
from ..core.models import (
    AnswerDraft,
    CourseDraft,
    Evaluation,
    GuideDraft,
    Task,
    TaskKind,
    is_valid_attempt_id,
    is_valid_course_id,
    is_valid_item_id,
    is_valid_module_id,
)
from ..core.storage import NotFoundError, Storage, StorageError, atomic_write_json, new_task_id
from ..core.study import StudyError, StudyService, default_now
from .base import LLMProvider, ProviderError
from .parsing import ResponseFormatError, validate_response
from .prompts import build_prompt


class TaskValidationError(Exception):
    """Não foi possível aplicar a resposta estruturada ao estado da aplicação."""


@dataclass
class TaskRunResult:
    applied: bool
    task: Task | None = None
    redirect_url: str | None = None


class TaskService:
    def __init__(
        self,
        storage: Storage,
        study: StudyService,
        provider: LLMProvider | None,
        provider_error: str | None = None,
        now_fn: Callable[[], datetime] | None = None,
        ttl_days: int = 7,
        knowledge: KnowledgeService | None = None,
    ):
        self.storage = storage
        self.study = study
        self.provider = provider
        self.provider_error = provider_error
        self._now_fn = now_fn or study._now_fn or default_now
        self.ttl_days = ttl_days
        self.knowledge = knowledge

    def now(self) -> datetime:
        return self._now_fn()

    @staticmethod
    def _allowed_refs(kind: TaskKind, payload: dict[str, Any]) -> set[str] | None:
        """Rótulos [F1]/[N1] fornecidos à IA em tarefas de consulta."""
        if kind != TaskKind.ASK:
            return None
        refs = payload.get("refs")
        if not isinstance(refs, list):
            return set()
        return {str(item.get("ref")) for item in refs if isinstance(item, dict) and item.get("ref")}

    # -- criação / execução -------------------------------------------------

    def _make_task(
        self,
        kind: TaskKind,
        prompt: str,
        payload: dict[str, Any],
        course_id: str | None,
        module_id: str | None,
        *,
        source: str,
        error: str | None,
        draft_response: str | None = None,
    ) -> Task:
        return Task(
            id=new_task_id(),
            kind=kind,
            prompt=prompt,
            payload=payload,
            course_id=course_id,
            module_id=module_id,
            created_at=self.now(),
            source=source,  # type: ignore[arg-type]
            error=error,
            draft_response=draft_response,
        )

    def create_and_run(
        self,
        kind: TaskKind,
        payload: dict[str, Any],
        *,
        course_id: str | None = None,
        module_id: str | None = None,
        locale: str | None = None,
    ) -> TaskRunResult:
        """Gera o prompt e tenta executar inline; se não der, cria uma tarefa para colar a resposta."""
        kind = TaskKind(kind)
        prompt = build_prompt(kind, payload, locale=locale)
        provider = self.provider
        if provider is None or provider.name == "manual":
            notice = self.provider_error if provider is None else None
            task = self._make_task(kind, prompt, payload, course_id, module_id, source="manual", error=notice)
            self.storage.save_task(task)
            return TaskRunResult(applied=False, task=task)

        try:
            raw = provider.generate(prompt)
        except ProviderError as exc:
            task = self._make_task(
                kind,
                prompt,
                payload,
                course_id,
                module_id,
                source="api",
                error=f"A chamada à IA falhou: {exc}",
            )
            self.storage.save_task(task)
            return TaskRunResult(applied=False, task=task)

        try:
            structured = validate_response(kind, raw, allowed_refs=self._allowed_refs(kind, payload))
        except ResponseFormatError as exc:
            task = self._make_task(
                kind,
                prompt,
                payload,
                course_id,
                module_id,
                source="api",
                error=f"A IA respondeu, mas o conteúdo não foi aceito: {exc}",
                draft_response=raw,
            )
            self.storage.save_task(task)
            return TaskRunResult(applied=False, task=task)

        try:
            redirect_url = self._apply(kind, payload, structured)
        except (TaskValidationError, StudyError, StorageError) as exc:
            task = self._make_task(
                kind,
                prompt,
                payload,
                course_id,
                module_id,
                source="api",
                error=f"A IA respondeu, mas não foi possível aplicar o resultado: {exc}",
                draft_response=raw,
            )
            self.storage.save_task(task)
            return TaskRunResult(applied=False, task=task)

        return TaskRunResult(applied=True, redirect_url=redirect_url)

    def submit_manual(self, task_id: str, text: str) -> str:
        """Valida a resposta colada e aplica; a tarefa é removida somente em caso de sucesso."""
        task = self.storage.load_task(task_id)
        structured = validate_response(task.kind, text, allowed_refs=self._allowed_refs(task.kind, task.payload))
        redirect_url = self._apply(task.kind, task.payload, structured)
        self.storage.delete_task(task_id)
        return redirect_url

    def discard(self, task_id: str) -> str:
        task = self.storage.load_task(task_id)
        payload = task.payload or {}
        course_id = payload.get("course_id")
        module_id = payload.get("module_id")
        if task.kind == TaskKind.EVALUATION and is_valid_course_id(course_id) and is_valid_module_id(module_id):
            url = f"/sessao/{course_id}/{module_id}"
        elif task.kind == TaskKind.GUIDE and is_valid_course_id(course_id) and is_valid_module_id(module_id):
            url = f"/cursos/{course_id}/modulos/{module_id}"
        elif task.kind == TaskKind.ASK:
            return_url = payload.get("return_url")
            url = return_url if isinstance(return_url, str) and return_url.startswith("/") else "/"
        elif task.kind == TaskKind.COURSE_DRAFT:
            url = "/novo"
        else:
            url = "/"
        self.storage.delete_task(task_id)
        return url

    # -- aplicação ----------------------------------------------------------

    def _apply(self, kind: TaskKind, payload: dict[str, Any], structured: Any) -> str:
        if kind == TaskKind.COURSE_DRAFT:
            if not isinstance(structured, CourseDraft):
                raise TaskValidationError("resposta não é um rascunho de curso")
            try:
                course_id = apply_course_draft(self.storage, payload, structured, now=self.now())
            except (ValueError, KeyError, TypeError) as exc:
                raise TaskValidationError(f"dados inválidos para criar o curso: {exc}") from exc
            return f"/cursos/{course_id}"

        if kind == TaskKind.GUIDE:
            if not isinstance(structured, GuideDraft):
                raise TaskValidationError("resposta não é um guia enxuto")
            course_id = str(payload.get("course_id", ""))
            module_id = str(payload.get("module_id", ""))
            if not is_valid_course_id(course_id) or not is_valid_module_id(module_id):
                raise TaskValidationError("tarefa de guia sem curso/módulo válidos")
            with self.storage.lock(course_id):
                roadmap = self.storage.load_roadmap(course_id)
                if roadmap.module_meta(module_id) is None:
                    raise TaskValidationError("o módulo desta tarefa não existe mais")
                self.storage.write_guide(course_id, module_id, structured.guide_markdown)
                provenance_path = self.storage.module_dir(course_id, module_id) / "guia-enxuto.fontes.json"
                refs = payload.get("knowledge_refs")
                if isinstance(refs, list) and refs:
                    atomic_write_json(
                        provenance_path,
                        {
                            "gerado_em": self.now().isoformat(),
                            "modo": str(payload.get("knowledge_mode") or "lexical"),
                            "fontes": refs,
                        },
                    )
                else:
                    try:
                        provenance_path.unlink()
                    except FileNotFoundError:
                        pass
            return f"/cursos/{course_id}/modulos/{module_id}"

        if kind == TaskKind.ASK:
            if not isinstance(structured, AnswerDraft):
                raise TaskValidationError("resposta não é uma consulta respondida")
            if self.knowledge is None:
                raise TaskValidationError("serviço de conhecimento indisponível nesta instância")
            course_id = str(payload.get("course_id", ""))
            question = str(payload.get("question", "")).strip()
            if not is_valid_course_id(course_id) or not question:
                raise TaskValidationError("tarefa de consulta sem curso/pergunta válidos")
            refs = payload.get("refs")
            refs_clean = [item for item in refs if isinstance(item, dict)] if isinstance(refs, list) else []
            allowed = self._allowed_refs(kind, payload) or set()
            unknown = [ref for ref in structured.cited_refs if ref not in allowed]
            if unknown:
                raise TaskValidationError(
                    f"cited_refs contém referências que não foram fornecidas: {', '.join(unknown)}"
                )
            warning_value = payload.get("knowledge_warning")
            record = self.knowledge.append_consulta(
                course_id,
                question=question,
                answer=structured,
                refs=refs_clean,
                mode_used=str(payload.get("knowledge_mode") or "lexical"),
                warning=str(warning_value) if warning_value else None,
                now=self.now(),
            )
            return_url = payload.get("return_url")
            if not (isinstance(return_url, str) and return_url.startswith("/")):
                return_url = f"/cursos/{course_id}/conhecimento/busca"
            separator = "&" if "?" in return_url else "?"
            return f"{return_url}{separator}{urlencode({'consulta': record.id})}"

        if kind == TaskKind.EVALUATION:
            if not isinstance(structured, Evaluation):
                raise TaskValidationError("resposta não é uma avaliação")
            course_id = str(payload.get("course_id", ""))
            module_id = str(payload.get("module_id", ""))
            item_id = str(payload.get("item_id", ""))
            attempt_id = str(payload.get("attempt_id", ""))
            if not (
                is_valid_course_id(course_id)
                and is_valid_module_id(module_id)
                and is_valid_item_id(item_id)
                and is_valid_attempt_id(attempt_id)
            ):
                raise TaskValidationError("tarefa de avaliação com identificadores inválidos")
            try:
                elapsed = payload.get("elapsed_seconds")
                elapsed_seconds = float(elapsed) if elapsed is not None else None
            except (TypeError, ValueError):
                elapsed_seconds = None
            raw_refs = payload.get("knowledge_refs")
            knowledge_refs = [
                f"[{item.get('ref')}] {item.get('citation')}"
                for item in (raw_refs if isinstance(raw_refs, list) else [])
                if isinstance(item, dict) and item.get("ref") and item.get("citation")
            ]
            self.study.apply_attempt(
                course_id,
                module_id,
                item_id,
                answer_text=str(payload.get("answer", "")),
                correct=structured.correct,
                quality=structured.quality,
                error_type=structured.error_type,
                feedback=structured.feedback_markdown,
                elapsed_seconds=elapsed_seconds,
                source="sessao",
                attempt_id=attempt_id,
                ts=self.now(),
                knowledge_refs=knowledge_refs,
            )
            return f"/tentativas/{attempt_id}"

        raise TaskValidationError(f"tipo de tarefa desconhecido: {kind!r}")

    # -- manutenção ---------------------------------------------------------

    def load_task(self, task_id: str) -> Task:
        return self.storage.load_task(task_id)

    def cleanup_expired(self, now: datetime | None = None) -> int:
        return self.storage.cleanup_expired_tasks(self.ttl_days, now or self.now())


__all__ = ["TaskRunResult", "TaskService", "TaskValidationError", "NotFoundError"]
