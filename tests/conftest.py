"""Fixtures e helpers compartilhados pelos testes."""

from __future__ import annotations

import copy
import json
import re
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from ultraprendizado.config import Settings
from ultraprendizado.core.ingest import apply_course_draft
from ultraprendizado.core.models import CourseDraft, StudyMode
from ultraprendizado.core.storage import Storage
from ultraprendizado.core.study import StudyService
from ultraprendizado.llm.parsing import validate_response
from ultraprendizado.llm.providers import ManualBridgeProvider
from ultraprendizado.main import create_app

TODAY = datetime(2026, 1, 10, 9, 0)  # sábado, hora local


class FrozenClock:
    def __init__(self, now: datetime = TODAY):
        self.current = now

    def __call__(self) -> datetime:
        return self.current

    def now(self) -> datetime:
        return self.current

    def set(self, now: datetime) -> None:
        self.current = now

    def advance(self, **kwargs: Any) -> datetime:
        self.current = self.current + timedelta(**kwargs)
        return self.current


# ---------------------------------------------------------------------------
# Rascunhos de exemplo
# ---------------------------------------------------------------------------


def skill_draft(title: str = "Python na prática") -> dict[str, Any]:
    return copy.deepcopy(
        {
            "title": title,
            "anchor": "Construir um CLI de tarefas em Python",
            "blueprint_markdown": (
                "# Python na prática\n\n## Conceitos\n- funções e tipos\n\n"
                "## Fatos\n- sintaxe básica\n\n## Procedimentos\n- escrever scripts\n\n"
                "## Projeto âncora\nCLI de tarefas."
            ),
            "modules": [
                {
                    "title": "Fundamentos",
                    "priority": "A",
                    "rationale": "Base necessária para tudo",
                    "items": [
                        {
                            "type": "challenge",
                            "prompt": "Escreva uma função que inverta uma string.",
                            "answer_key": "Usa slicing [::-1]; aceita qualquer str e retorna str.",
                            "explanation": "Slicing com passo -1 percorre a string de trás para frente.",
                            "tags": ["strings"],
                        },
                        {
                            "type": "feynman",
                            "prompt": "Explique a diferença entre listas e tuplas em Python.",
                            "answer_key": "Listas são mutáveis; tuplas são imutáveis e hashable.",
                            "explanation": "Mutabilidade afeta uso como chave de dicionário.",
                            "tags": ["tipos"],
                        },
                        {
                            "type": "flashcard",
                            "prompt": "Qual palavra-chave define uma função em Python?",
                            "answer_key": "def",
                            "explanation": "",
                            "tags": ["sintaxe"],
                        },
                        {
                            "type": "flashcard",
                            "prompt": "Qual função converte uma string numérica em inteiro?",
                            "answer_key": "int()",
                            "explanation": "",
                            "tags": ["sintaxe"],
                        },
                    ],
                },
                {
                    "title": "Arquivos",
                    "priority": "B",
                    "rationale": "Persistência de dados",
                    "items": [
                        {
                            "type": "challenge",
                            "prompt": "Leia um arquivo CSV e conte as linhas.",
                            "answer_key": "Abrir com open(..., encoding='utf-8') e iterar com csv.reader.",
                            "explanation": "Sempre use with para fechar o arquivo.",
                            "tags": ["csv"],
                        },
                        {
                            "type": "feynman",
                            "prompt": "Explique o que são gerenciadores de contexto.",
                            "answer_key": "Objetos com __enter__/__exit__ que garantem limpeza de recursos.",
                            "explanation": "",
                            "tags": ["with"],
                        },
                        {
                            "type": "flashcard",
                            "prompt": "O que faz a instrução with open(...)?",
                            "answer_key": "Abre o arquivo e garante o fechamento ao sair do bloco.",
                            "explanation": "",
                            "tags": ["arquivos"],
                        },
                    ],
                },
            ],
        }
    )


EXAM_QUESTIONS: dict[str, list[dict[str, Any]]] = {
    "Fundamentos e Arquitetura": [
        {
            "type": "question",
            "prompt": "Qual serviço da AWS executa código sem provisionar servidores?",
            "options": ["EC2", "Lambda", "S3", "RDS"],
            "correct_options": [1],
            "answer_key": "B) Lambda — computação serverless orientada a eventos.",
            "explanation": "O Lambda escala automaticamente e você paga por execução.",
            "tags": ["computação"],
        },
        {
            "type": "question",
            "prompt": "Qual serviço armazena objetos de forma durável e escalável?",
            "options": ["Amazon S3", "Amazon EBS", "Amazon EFS", "AWS Storage Gateway"],
            "correct_options": [0],
            "answer_key": "A) Amazon S3 — armazenamento de objetos.",
            "explanation": "S3 guarda objetos em buckets; EBS e EFS são armazenamento em bloco/arquivo.",
            "tags": ["armazenamento"],
        },
        {
            "type": "question",
            "prompt": "No modelo de responsabilidade compartilhada, cabe AO CLIENTE:",
            "options": [
                "Segurança física dos data centers",
                "Segurança do hipervisor",
                "Gerenciar usuários e permissões do IAM",
                "Disponibilidade da infraestrutura global",
            ],
            "correct_options": [2],
            "answer_key": "C) Gerenciar usuários e permissões do IAM.",
            "explanation": "Segurança 'na nuvem' é do cliente; 'da nuvem' é da AWS.",
            "tags": ["segurança"],
        },
        {
            "type": "question",
            "prompt": "Certo ou errado: o Amazon S3 oferece durabilidade de 99,999999999% (11 noves).",
            "options": ["Certo", "Errado"],
            "correct_options": [0],
            "answer_key": "Certo — o S3 Standard é projetado para 11 noves de durabilidade.",
            "explanation": "Durabilidade não é o mesmo que disponibilidade.",
            "tags": ["armazenamento"],
        },
    ],
    "Segurança": [
        {
            "type": "question",
            "prompt": "Qual princípio recomenda conceder apenas as permissões necessárias?",
            "options": ["Privilégio mínimo", "Defesa em profundidade", "Zero trust", "Segregação de funções"],
            "correct_options": [0],
            "answer_key": "A) Privilégio mínimo (least privilege).",
            "explanation": "Cada identidade recebe só o que precisa para a tarefa.",
            "tags": ["iam"],
        },
        {
            "type": "question",
            "prompt": "Qual recurso permite exigir MFA para ações sensíveis no IAM?",
            "options": [
                "Service Control Policies",
                "Permission boundaries",
                "Políticas de condição com aws:MultiFactorAuthPresent",
                "AWS Organizations",
            ],
            "correct_options": [2],
            "answer_key": "C) Políticas de condição com aws:MultiFactorAuthPresent.",
            "explanation": "Condições avaliam o contexto da requisição, inclusive MFA.",
            "tags": ["iam"],
        },
        {
            "type": "question",
            "prompt": "Qual serviço gerencia chaves de criptografia na AWS?",
            "options": ["AWS KMS", "AWS Shield", "AWS WAF", "Amazon GuardDuty"],
            "correct_options": [0],
            "answer_key": "A) AWS KMS.",
            "explanation": "KMS cria e controla chaves criptográficas.",
            "tags": ["criptografia"],
        },
        {
            "type": "question",
            "prompt": "Certo ou errado: o Security Group é stateful e o Network ACL é stateless.",
            "options": ["Certo", "Errado"],
            "correct_options": [0],
            "answer_key": "Certo — Security Groups mantêm estado; NACLs não.",
            "explanation": "Por isso a NACL precisa de regras de entrada e saída.",
            "tags": ["redes"],
        },
    ],
}


def exam_draft(title: str = "Certificação Exemplo") -> dict[str, Any]:
    return copy.deepcopy(
        {
            "title": title,
            "anchor": "Passar na certificação com pelo menos 75%",
            "blueprint_markdown": (
                "# Certificação Exemplo\n\n## Prioridades\n- **A**: Fundamentos e Arquitetura (alta incidência)\n"
                "- **B**: Segurança\n\n> Pesos estimados com base no formato público da prova."
            ),
            "modules": [
                {
                    "title": title_mod,
                    "priority": "A" if idx == 0 else "B",
                    "rationale": "Conteúdo da prova",
                    "items": items,
                }
                for idx, (title_mod, items) in enumerate(EXAM_QUESTIONS.items())
            ],
        }
    )


def parse_draft(draft: dict[str, Any]) -> CourseDraft:
    return validate_response("course_draft", json.dumps(draft))


def make_course(
    storage: Storage,
    clock: FrozenClock,
    draft: dict[str, Any] | None = None,
    *,
    mode: str = "exam",
    title: str | None = None,
    material_text: str | None = None,
) -> str:
    active_draft = draft or (exam_draft() if mode == "exam" else skill_draft())
    payload: dict[str, Any] = {"mode": mode, "title": title, "daily_minutes": 30, "objective": "Objetivo de teste"}
    if material_text:
        payload["material_text"] = material_text
    return apply_course_draft(storage, payload, parse_draft(active_draft), now=clock.now())


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def clock() -> FrozenClock:
    return FrozenClock()


@pytest.fixture
def storage(tmp_path, clock) -> Storage:
    return Storage(tmp_path / "data")


@pytest.fixture
def study(storage, clock) -> StudyService:
    return StudyService(storage, now_fn=clock)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(_env_file=None, data_dir=tmp_path / "data", llm_provider="manual")


@pytest.fixture
def app(settings, clock):
    return create_app(settings, now_fn=clock)


@pytest.fixture
def client(app):
    return TestClient(app, base_url="http://127.0.0.1")


# ---------------------------------------------------------------------------
# Fake provider e helpers de fluxo web
# ---------------------------------------------------------------------------


class FakeProvider:
    """Provedor de IA falso: devolve respostas pré-programadas (ou levanta exceções)."""

    def __init__(self, responses: list[Any] | None = None, name: str = "fake_api"):
        self.responses: list[Any] = list(responses or [])
        self.prompts: list[str] = []
        self.name = name

    def generate(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if not self.responses:
            raise AssertionError("FakeProvider sem respostas programadas")
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


class FakeEmbedder:
    """Embedder determinístico para testes do modo híbrido (sem baixar modelo).

    Mapeia palavras-chave para dimensões fixas; textos sem palavra-chave caem
    em dimensões derivadas de hash. `fail=True` simula modelo indisponível.
    """

    KEYWORDS = {
        0: ("servidor", "serverless", "lambda", "computacao", "funcao", "nuvem"),
        1: ("objeto", "bucket", "s3", "armazenamento", "arquivo"),
        2: ("criptografia", "chave", "kms", "criptografar"),
        3: ("senha", "mfa", "autenticacao", "permissao", "iam", "usuario"),
        4: ("rede", "security", "group", "nacl", "firewall", "porta"),
        5: ("lista", "tupla", "mutavel", "imutavel"),
        6: ("banco", "sql", "tabela", "consulta"),
    }
    DIM = 8

    def __init__(self, model_name: str = "fake-embedder", *, fail: bool = False):
        self.name = "fake"
        self.model_name = model_name
        self.fail = fail
        self.calls: list[list[str]] = []

    def encode(self, texts: list[str]):
        import numpy as np

        from ultraprendizado.core.knowledge.bm25 import fold
        from ultraprendizado.core.knowledge.embeddings import EmbeddingError, normalize_rows

        if self.fail:
            raise EmbeddingError("embeddings locais indisponíveis: falha simulada no modelo")
        self.calls.append(list(texts))
        rows = []
        for text in texts:
            folded = fold(text)
            vector = np.zeros(self.DIM, dtype=np.float32)
            matched = False
            for dim, words in self.KEYWORDS.items():
                for word in words:
                    if word in folded:
                        vector[dim] += 1.0
                        matched = True
            if not matched:
                import hashlib

                digest = hashlib.sha256(folded.encode("utf-8")).digest()
                vector[int(digest[0]) % 6] += 1.0
                vector[7] = 0.05
            rows.append(vector)
        if not rows:
            return np.zeros((0, self.DIM), dtype=np.float32)
        return normalize_rows(np.asarray(rows, dtype=np.float32))


def create_course_via_bridge(
    client: TestClient,
    draft: dict[str, Any],
    *,
    mode: str = "exam",
    title: str = "",
    objective: str = "Objetivo de teste",
    extra: dict[str, Any] | None = None,
) -> str:
    """Cria curso pelo fluxo Manual Bridge e devolve o course_id."""
    data: dict[str, Any] = {"mode": mode, "title": title, "objective": objective, "daily_minutes": "30"}
    if extra:
        data.update(extra)
    response = client.post("/novo", data=data, follow_redirects=False)
    assert response.status_code == 303, response.text[:500]
    location = response.headers["location"]
    match = re.match(r"^/tarefas/([0-9a-f]{32})", location)
    assert match, location
    task_id = match.group(1)
    page = client.get(f"/tarefas/{task_id}")
    assert page.status_code == 200
    applied = client.post(
        f"/tarefas/{task_id}",
        data={"response_text": json.dumps(draft, ensure_ascii=False)},
        follow_redirects=False,
    )
    assert applied.status_code == 303, applied.text[:800]
    location = applied.headers["location"]
    course_match = re.match(r"^/cursos/([a-z0-9-]+)", location)
    assert course_match, location
    return course_match.group(1)


def wait_for_task_id(location: str) -> str:
    match = re.match(r"^/tarefas/([0-9a-f]{32})", location)
    assert match, location
    return match.group(1)


def attempt_id_from_location(location: str) -> str:
    match = re.match(r"^/tentativas/([0-9a-f]{32})", location)
    assert match, location
    return match.group(1)


__all__ = [
    "FakeEmbedder",
    "FakeProvider",
    "FrozenClock",
    "ManualBridgeProvider",
    "StudyMode",
    "TODAY",
    "attempt_id_from_location",
    "create_course_via_bridge",
    "exam_draft",
    "make_course",
    "parse_draft",
    "skill_draft",
    "wait_for_task_id",
]
