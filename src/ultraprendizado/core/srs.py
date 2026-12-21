"""Algoritmo de repetição espaçada SM-2 adaptado (qualidade inteira de 0 a 5)."""

from __future__ import annotations

from datetime import datetime, timedelta

from .models import SRSState

MIN_EASE_FACTOR = 1.3
DEFAULT_EASE_FACTOR = 2.5


def updated_ease(ease_factor: float, quality: int) -> float:
    """Atualiza o fator de facilidade (EF) para qualquer qualidade, com piso 1.3."""
    delta = 0.1 - (5 - quality) * (0.08 + (5 - quality) * 0.02)
    return max(MIN_EASE_FACTOR, round(ease_factor + delta, 4))


def review(state: SRSState, quality: int, reviewed_at: datetime) -> SRSState:
    """Aplica uma revisão SM-2 e devolve o novo estado.

    - ``quality < 3``: lapsos resetam ``reps`` e o intervalo para 1 dia.
    - ``quality >= 3``: 1º acerto = 1 dia; 2º = 6 dias; depois ``round(intervalo * EF')``.
    - O vencimento é sempre contado a partir da data local da revisão.
    """
    if isinstance(quality, bool) or not isinstance(quality, int) or not 0 <= quality <= 5:
        raise ValueError("quality deve ser um inteiro entre 0 e 5")

    ease = updated_ease(state.ease_factor, quality)

    if quality < 3:
        reps = 0
        interval = 1
    else:
        reps = state.reps + 1
        if reps == 1:
            interval = 1
        elif reps == 2:
            interval = 6
        else:
            interval = max(1, int(round(state.interval_days * ease)))

    due = reviewed_at.date() + timedelta(days=interval)
    return state.model_copy(
        update={
            "interval_days": interval,
            "ease_factor": ease,
            "reps": reps,
            "due_date": due,
            "last_reviewed_at": reviewed_at,
            "last_quality": quality,
        }
    )


def quality_for_objective(correct: bool) -> int:
    """Mapeamento padrão para questões objetivas: acerto = 4, erro = 1."""
    return 4 if correct else 1
