import json

import pytest

from tests.conftest import exam_draft, skill_draft
from ultraprendizado.core.models import CourseDraft, ErrorType, Evaluation, GuideDraft
from ultraprendizado.llm.parsing import (
    ResponseFormatError,
    extract_json_object,
    validate_response,
)
from ultraprendizado.llm.prompts import build_prompt, course_draft_prompt, evaluation_prompt, guide_prompt


def test_extract_json_object_handles_plain_fenced_and_preamble_text():
    payload = {"a": 1, "b": [1, 2]}
    assert extract_json_object(json.dumps(payload)) == payload
    assert extract_json_object(f"```json\n{json.dumps(payload)}\n```") == payload
    assert extract_json_object(f"Claro! Aqui está:\n```\n{json.dumps(payload)}\n```\nBons estudos.") == payload
    assert extract_json_object('Texto com {chaves} antes. Resposta: {"ok": true} fim') == {"ok": True}


def test_extract_json_object_uses_first_valid_object_and_nested_text():
    text = 'Aviso: { isto não fecha. Depois: {"value": "contém } e { chaves", "nested": {"x": [1, 2]}}'
    assert extract_json_object(text) == {"value": "contém } e { chaves", "nested": {"x": [1, 2]}}


@pytest.mark.parametrize("text", ["", "   ", "sem json", "[1, 2, 3]", "{quebrado", "null", "```json\nnada\n```"])
def test_extract_json_object_rejects_invalid_input(text):
    with pytest.raises(ResponseFormatError):
        extract_json_object(text)


def test_validate_response_accepts_valid_drafts():
    draft = validate_response("course_draft", json.dumps(skill_draft()))
    assert isinstance(draft, CourseDraft)
    assert draft.title == "Python na prática"
    guide = validate_response("guide", '```json\n{"guide_markdown": "# Guia"}\n```')
    assert isinstance(guide, GuideDraft)
    evaluation = validate_response("evaluation", '{"quality": 4, "error_type": "none", "feedback_markdown": "ok"}')
    assert isinstance(evaluation, Evaluation) and evaluation.correct


def test_validate_response_reports_schema_errors_in_portuguese():
    bad = exam_draft()
    bad["modules"][0]["items"][0]["options"] = ["EC2"]  # só uma alternativa, com correct_options=[1]
    with pytest.raises(ResponseFormatError) as exc_info:
        validate_response("course_draft", json.dumps(bad))
    message = str(exc_info.value)
    assert "formato esperado" in message
    assert "question exige ao menos 2 alternativas" in message


def test_validate_response_rejects_incoherent_evaluation():
    with pytest.raises(ResponseFormatError) as exc_info:
        validate_response("evaluation", '{"quality": 1, "error_type": "none"}')
    assert "error_type" in str(exc_info.value)


def test_validate_response_guide_requires_markdown():
    with pytest.raises(ResponseFormatError):
        validate_response("guide", '{"guide_markdown": "  "}')


def test_validate_response_unknown_kind_raises():
    with pytest.raises(ValueError):
        validate_response("desconhecido", "{}")


def test_prompts_include_mode_rules_schema_and_payload():
    payload = {
        "mode": "exam",
        "title": "Certificação X",
        "objective": "Passar",
        "level": "intermediario",
        "daily_minutes": 45,
        "target_date": "2026-06-01",
        "material_text": "CONTEÚDO DO EDITAL",
        "material_truncated": True,
    }
    prompt = course_draft_prompt(payload)
    assert "MODO EXAM" in prompt
    assert "blueprint_markdown" in prompt and "correct_options" in prompt
    assert "CONTEÚDO DO EDITAL" in prompt and "Certificação X" in prompt
    assert "SOMENTE com um único objeto JSON válido" in prompt
    skill_prompt = course_draft_prompt({"mode": "skill", "objective": "Aprender X"})
    assert "MODO SKILL" in skill_prompt and "Projeto Âncora" in skill_prompt

    guide = guide_prompt({"course_title": "C", "module_title": "M", "items": []})
    assert "guide_markdown" in guide and "M" in guide

    evaluation = evaluation_prompt(
        {"prompt": "P?", "answer_key": "R", "student_answer": "minha resposta", "mode": "skill", "item_type": "feynman"}
    )
    assert "RUBRICA DE QUALIDADE" in evaluation and "minha resposta" in evaluation
    assert "pegadinha" in evaluation and "error_type" in evaluation


def test_build_prompt_dispatch():
    assert "MODO" in build_prompt("course_draft", {"mode": "skill"})
    assert "guide_markdown" in build_prompt("guide", {})
    assert "RUBRICA" in build_prompt("evaluation", {})
    with pytest.raises(ValueError):
        build_prompt("nope", {})


def test_evaluation_enum_serialization_uses_values():
    evaluation = Evaluation(quality=1, error_type=ErrorType.TRAP)
    dumped = evaluation.model_dump(mode="json")
    assert dumped["error_type"] == "pegadinha"
    parsed = Evaluation.model_validate({"quality": 3, "error_type": "none"})
    assert parsed.error_type is ErrorType.NONE
