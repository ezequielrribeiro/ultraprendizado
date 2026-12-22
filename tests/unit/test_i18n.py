"""Testes da camada de internacionalização (pt-BR/en-US) e dos prompts traduzidos."""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

from ultraprendizado.i18n import (
    DEFAULT_LOCALE,
    LOCALE_COOKIE,
    SUPPORTED_LOCALES,
    current_locale,
    locale_from_accept_language,
    normalize_locale,
    reset_locale,
    resolve_locale,
    set_locale,
    t,
)
from ultraprendizado.llm.prompts import (
    answer_prompt,
    build_prompt,
    course_draft_prompt,
    evaluation_prompt,
    guide_prompt,
)

SRC = Path(__file__).resolve().parents[2] / "src" / "ultraprendizado"
CATALOGS = SRC / "web" / "locales"
PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


def _catalog(locale: str) -> dict[str, str]:
    return json.loads((CATALOGS / f"{locale}.json").read_text(encoding="utf-8"))


def _used_msgids() -> set[str]:
    msgs: set[str] = set()
    for path in (SRC / "web" / "templates").glob("*.html"):
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"\bt\(\s*'((?:[^'\\]|\\.)*)'", text):
            msgs.add(match.group(1).replace("\\'", "'"))
        for match in re.finditer(r'\bt\(\s*"((?:[^"\\]|\\.)*)"', text):
            msgs.add(match.group(1).replace('\\"', '"'))
    for path in SRC.rglob("*.py"):
        if path.name == "i18n.py":
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover - arquivo inválido
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else (func.attr if isinstance(func, ast.Attribute) else "")
            if name not in ("t", "translate") or not node.args:
                continue
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                msgs.add(first.value)
    return msgs


def test_locale_resolution_priority_and_accept_language():
    assert resolve_locale("en-US", "pt-BR,pt;q=0.9") == "en-US"
    assert resolve_locale(None, "en-US,en;q=0.9,pt;q=0.8") == "en-US"
    assert resolve_locale(None, "pt-BR,pt;q=0.9,en;q=0.8") == "pt-BR"
    assert resolve_locale(None, "fr-FR,es;q=0.9") == DEFAULT_LOCALE
    assert resolve_locale("xx-YY", "en") == "en-US"
    assert locale_from_accept_language("fr;q=1, en;q=0.5, pt;q=0.4") == "en-US"
    assert normalize_locale("en_us") == "en-US"
    assert normalize_locale("pt") == "pt-BR"
    assert normalize_locale("") is None
    assert set(SUPPORTED_LOCALES) == {"pt-BR", "en-US"}
    assert LOCALE_COOKIE == "ultraprendizado_lang"


def test_translate_uses_context_locale_and_fallback():
    token = set_locale("en-US")
    try:
        assert current_locale() == "en-US"
        assert t("Hoje") == "Today"
        assert t("{count} itens", count=3) == "3 items"
        # chave ausente cai no próprio msgid
        assert t("Mensagem inexistente sem tradução") == "Mensagem inexistente sem tradução"
    finally:
        reset_locale(token)
    assert current_locale() == DEFAULT_LOCALE
    assert t("Hoje") == "Hoje"


def test_en_us_catalog_covers_all_used_msgids_and_placeholders():
    catalog = _catalog("en-US")
    used = _used_msgids()
    missing = sorted(msg for msg in used if msg not in catalog)
    assert missing == []
    broken_placeholders = []
    for msg in used:
        template = catalog[msg]
        if set(PLACEHOLDER_RE.findall(msg)) != set(PLACEHOLDER_RE.findall(template)):
            broken_placeholders.append((msg, template))
    assert broken_placeholders == []
    assert all(isinstance(value, str) and value.strip() for value in catalog.values())


def test_prompts_english_locale_translate_instructions_and_keep_enum_values():
    exam = course_draft_prompt({"mode": "exam", "objective": "Pass exam"}, locale="en-US")
    assert "EXAM MODE" in exam and "Respond ONLY with a single valid JSON object" in exam
    assert '["True", "False"]' in exam
    assert "MODO EXAM" not in exam and "português do Brasil" not in exam

    skill = course_draft_prompt({"mode": "skill", "objective": "Learn X"}, locale="en-US")
    assert "SKILL MODE" in skill and "Anchor Project" in skill

    guide = guide_prompt({"course_title": "C", "module_title": "M", "items": []}, locale="en-US")
    assert "guide_markdown" in guide and "in English (US)" in guide

    evaluation = evaluation_prompt({"prompt": "P?", "answer_key": "R"}, locale="en-US")
    assert "QUALITY RUBRIC" in evaluation
    # valores persistidos de enum continuam fixos
    for literal in ('"none"', '"lacuna"', '"pegadinha"', '"atencao"'):
        assert literal in evaluation
    assert "RUBRICA DE QUALIDADE" not in evaluation

    answer = answer_prompt({"question": "Q?", "knowledge_context": "[F1] trecho"}, locale="en-US")
    assert 'answer_markdown' in answer and "in English (US)" in answer

    # padrão pt-BR preservado
    default_eval = evaluation_prompt({"prompt": "P?", "answer_key": "R"})
    assert "RUBRICA DE QUALIDADE" in default_eval
    assert "em português do Brasil" in default_eval
    assert "MODO SKILL" in build_prompt("course_draft", {"mode": "skill"})
    assert "EXAM MODE" in build_prompt("course_draft", {"mode": "exam"}, locale="en-US")


def test_prompt_locale_uses_current_context_locale():
    token = set_locale("en-US")
    try:
        assert "EXAM MODE" in build_prompt("course_draft", {"mode": "exam"})
    finally:
        reset_locale(token)
    assert "MODO EXAM" in build_prompt("course_draft", {"mode": "exam"})
