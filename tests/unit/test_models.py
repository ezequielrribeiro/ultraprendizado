import pytest
from pydantic import ValidationError

from ultraprendizado.core.models import (
    CourseDraft,
    DraftItem,
    ErrorType,
    Evaluation,
    ItemType,
    Roadmap,
    SimQuestion,
    SRSState,
    StudyItem,
)


def base_item(**overrides):
    data = {"id": "q-001", "type": ItemType.QUESTION, "prompt": "Pergunta?", "answer_key": "A)"}
    data.update(overrides)
    return data


def test_valid_objective_question_sorts_correct_options():
    item = StudyItem(
        **base_item(
            options=["A", "B", "C"],
            correct_options=[2, 0],
            explanation="explica",
            tags=["x"],
        )
    )
    assert item.correct_options == [0, 2]
    assert item.is_objective is True
    assert item.srs == SRSState()
    assert item.srs.due_date is None


def test_question_requires_options_and_valid_correct_options():
    with pytest.raises(ValidationError):
        StudyItem(**base_item(options=["A"], correct_options=[0]))
    with pytest.raises(ValidationError):
        StudyItem(**base_item(options=["A", "B"], correct_options=[]))
    with pytest.raises(ValidationError):
        StudyItem(**base_item(options=["A", "B"], correct_options=[2]))
    with pytest.raises(ValidationError):
        StudyItem(**base_item(options=["A", "B"], correct_options=[1, 1]))
    with pytest.raises(ValidationError):
        StudyItem(**base_item(options=["A", "B"], correct_options=[-1]))


def test_open_question_has_no_options_and_is_not_objective():
    item = StudyItem(**base_item(options=[], correct_options=[]))
    assert item.options == [] and item.correct_options == [] and item.is_objective is False
    with pytest.raises(ValidationError):
        StudyItem(**base_item(options=[], correct_options=[0]))
    draft = DraftItem(type=ItemType.QUESTION, prompt="Explique o conceito.", answer_key="Pontos essenciais")
    assert draft.options == [] and draft.correct_options == []
    with pytest.raises(ValidationError):
        DraftItem(type=ItemType.QUESTION, prompt="P", answer_key="R", correct_options=[0])


def test_non_question_items_cannot_have_options_or_correct_options():
    with pytest.raises(ValidationError):
        StudyItem(**base_item(type=ItemType.FLASHCARD, options=["A", "B"]))
    with pytest.raises(ValidationError):
        StudyItem(**base_item(type=ItemType.CHALLENGE, correct_options=[0]))
    item = StudyItem(**base_item(type=ItemType.CHALLENGE))
    assert item.is_objective is False


def test_item_identifier_and_text_validation():
    with pytest.raises(ValidationError):
        StudyItem(**base_item(id="x-001", options=["A", "B"], correct_options=[0]))
    with pytest.raises(ValidationError):
        StudyItem(**base_item(id="../evil", options=["A", "B"], correct_options=[0]))
    with pytest.raises(ValidationError):
        StudyItem(**base_item(prompt="   ", options=["A", "B"], correct_options=[0]))
    with pytest.raises(ValidationError):
        StudyItem(**base_item(answer_key="", options=["A", "B"], correct_options=[0]))
    assert StudyItem(**base_item(id="fc-123", type=ItemType.FLASHCARD)).id == "fc-123"


def test_srs_state_bounds():
    with pytest.raises(ValidationError):
        SRSState(ease_factor=1.2)
    with pytest.raises(ValidationError):
        SRSState(interval_days=-1)
    with pytest.raises(ValidationError):
        SRSState(reps=-1)
    with pytest.raises(ValidationError):
        SRSState(last_quality=6)


def test_draft_item_question_validation():
    item = DraftItem(type=ItemType.QUESTION, prompt="P?", options=["A", "B"], correct_options=[1, 1], answer_key="B")
    assert item.correct_options == [1]
    with pytest.raises(ValidationError):
        DraftItem(type=ItemType.QUESTION, prompt="P?", options=["A"], correct_options=[0], answer_key="A")
    with pytest.raises(ValidationError):
        DraftItem(type=ItemType.QUESTION, prompt="P?", options=["A", "B"], correct_options=[], answer_key="A")
    with pytest.raises(ValidationError):
        DraftItem(type=ItemType.QUESTION, prompt="P?", options=["A", " "], correct_options=[0], answer_key="A")
    # não-questão ignora options na origem; o conversor limpa depois
    challenge = DraftItem(
        type=ItemType.CHALLENGE, prompt="P?", options=["A", "B"], correct_options=[0], answer_key="critério"
    )
    assert challenge.answer_key == "critério"


def test_course_draft_requires_modules_and_non_empty_fields():
    valid_module = {"title": "Módulo", "items": [{"type": "flashcard", "prompt": "P", "answer_key": "R"}]}
    with pytest.raises(ValidationError):
        CourseDraft(title="T", anchor="A", blueprint_markdown="B", modules=[])
    with pytest.raises(ValidationError):
        CourseDraft(title="T", anchor="A", blueprint_markdown="B", modules=[{"title": "M", "items": []}])
    with pytest.raises(ValidationError):
        CourseDraft(title=" ", anchor="A", blueprint_markdown="B", modules=[valid_module])
    draft = CourseDraft(title="T", anchor="A", blueprint_markdown="B", modules=[valid_module])
    assert draft.modules[0].priority.value == "B"


def test_evaluation_coherence_rules():
    ok = Evaluation(quality=4, error_type=ErrorType.NONE)
    assert ok.correct is True
    failed = Evaluation(quality=1, error_type=ErrorType.TRAP, gaps=["esqueceu X"])
    assert failed.correct is False
    with pytest.raises(ValidationError):
        Evaluation(quality=4, error_type=ErrorType.GAP)
    with pytest.raises(ValidationError):
        Evaluation(quality=1, error_type=ErrorType.NONE)
    with pytest.raises(ValidationError):
        Evaluation(quality=6, error_type=ErrorType.NONE)
    with pytest.raises(ValidationError):
        Evaluation(quality=2, error_type=ErrorType.ATTENTION, gaps="não é lista")


def test_roadmap_identifier_and_module_uniqueness():
    module = {"id": "01-intro", "title": "Intro"}
    with pytest.raises(ValidationError):
        Roadmap(id="Curso Inválido", title="T", mode="skill", created_at="2026-01-01T09:00:00", modules=[module])
    with pytest.raises(ValidationError):
        Roadmap(id="curso", title="T", mode="skill", created_at="2026-01-01T09:00:00", modules=[module, module])
    with pytest.raises(ValidationError):
        Roadmap(
            id="curso",
            title="T",
            mode="skill",
            created_at="2026-01-01T09:00:00",
            modules=[{"id": "1-intro", "title": "X"}],
        )
    roadmap = Roadmap(id="curso-1", title="T", mode="exam", created_at="2026-01-01T09:00:00", modules=[module])
    assert roadmap.module_meta("01-intro").title == "Intro"
    assert roadmap.module_meta("02-x") is None


def test_sim_question_pending_classification():
    pending = SimQuestion(module_id="01-a", item_id="q-001", answered=True, correct=False, error_type=None)
    assert pending.pending_classification is True
    assert SimQuestion(module_id="01-a", item_id="q-001", answered=True, correct=True).pending_classification is False
    assert SimQuestion(module_id="01-a", item_id="q-001", answered=False, correct=False).pending_classification is False
    assert (
        SimQuestion(
            module_id="01-a", item_id="q-001", answered=True, correct=False, error_type=ErrorType.GAP
        ).pending_classification
        is False
    )
