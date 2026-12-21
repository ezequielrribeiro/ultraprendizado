from datetime import datetime, timedelta

import pytest

from ultraprendizado.core.models import SRSState
from ultraprendizado.core.srs import quality_for_objective, review, updated_ease

DAY = datetime(2026, 1, 10, 9, 0)


def test_first_three_successes_follow_sm2_sequence():
    state = SRSState()
    r1 = review(state, 4, DAY)
    assert (r1.reps, r1.interval_days, r1.ease_factor) == (1, 1, 2.5)
    assert r1.due_date == DAY.date() + timedelta(days=1)
    assert r1.last_quality == 4 and r1.last_reviewed_at == DAY

    r2 = review(r1, 4, r1.due_date and datetime.combine(r1.due_date, datetime.min.time()))
    assert (r2.reps, r2.interval_days, r2.ease_factor) == (2, 6, 2.5)

    r3 = review(r2, 4, DAY)
    assert (r3.reps, r3.interval_days, r3.ease_factor) == (3, 15, 2.5)
    assert r3.due_date == DAY.date() + timedelta(days=15)

    r4 = review(r3, 4, DAY)
    assert (r4.reps, r4.interval_days) == (4, 38)  # round(15 * 2.5) = 38 (round half to even)


def test_quality_five_increases_ease_and_uses_updated_ease_for_interval():
    state = SRSState(reps=2, interval_days=6, ease_factor=2.5)
    result = review(state, 5, DAY)
    assert result.ease_factor == 2.6
    assert result.reps == 3
    assert result.interval_days == 16  # round(6 * 2.6) = 16


def test_quality_three_reduces_ease():
    state = SRSState(reps=2, interval_days=6, ease_factor=2.5)
    result = review(state, 3, DAY)
    assert result.ease_factor == 2.36
    assert result.reps == 3
    assert result.interval_days == 14  # round(6 * 2.36) = 14


@pytest.mark.parametrize("quality", [0, 1, 2])
def test_failures_reset_reps_and_interval(quality):
    state = SRSState(reps=5, interval_days=30, ease_factor=2.5, due_date=DAY.date() + timedelta(days=30))
    result = review(state, quality, DAY)
    assert result.reps == 0
    assert result.interval_days == 1
    assert result.due_date == DAY.date() + timedelta(days=1)
    assert result.last_quality == quality
    assert result.ease_factor < 2.5


def test_ease_factor_never_goes_below_floor():
    state = SRSState(ease_factor=1.3)
    for quality in (0, 1, 2, 3):
        result = review(state, quality, DAY)
        assert result.ease_factor == 1.3
    assert updated_ease(1.3, 0) == 1.3
    assert updated_ease(1.3, 5) == 1.4


def test_recovery_after_lapse_starts_from_one_day_again():
    state = SRSState(reps=2, interval_days=6, ease_factor=2.5)
    failed = review(state, 1, DAY)
    assert failed.reps == 0 and failed.interval_days == 1
    recovered = review(failed, 4, DAY + timedelta(days=1))
    assert recovered.reps == 1 and recovered.interval_days == 1
    again = review(recovered, 4, DAY + timedelta(days=2))
    assert again.reps == 2 and again.interval_days == 6


def test_due_date_counts_from_review_day_not_from_previous_due_date():
    late_day = DAY + timedelta(days=10)
    state = SRSState(reps=1, interval_days=1, ease_factor=2.5, due_date=DAY.date())
    result = review(state, 4, late_day)
    assert result.interval_days == 6
    assert result.due_date == late_day.date() + timedelta(days=6)


@pytest.mark.parametrize("bad", [-1, 6, 2.5, True, "4", None])
def test_invalid_quality_raises(bad):
    with pytest.raises(ValueError):
        review(SRSState(), bad, DAY)


def test_quality_for_objective():
    assert quality_for_objective(True) == 4
    assert quality_for_objective(False) == 1
