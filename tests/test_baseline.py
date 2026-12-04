from __future__ import annotations

import math

from llm_key_watchdog.detect.baseline import score_ewma, score_median_mad


def test_modified_z_matches_iglewicz_formula() -> None:
    history = [10.0, 11, 9, 10, 12, 10, 11, 9]
    scored = score_median_mad(history, 40, min_points=8, absolute_floor=1)
    assert scored is not None
    assert scored.center == 10
    assert scored.scale == 1
    assert scored.score == 0.6745 * 30
    assert scored.flat_break is False


def test_flat_baseline_break_when_mad_is_zero() -> None:
    scored = score_median_mad([0.0] * 8, 100, min_points=8, absolute_floor=10)
    assert scored is not None
    assert math.isinf(scored.score)
    assert scored.flat_break is True


def test_flat_baseline_does_not_alert_below_floor() -> None:
    scored = score_median_mad([5.0] * 8, 6, min_points=8, absolute_floor=10)
    assert scored is not None
    assert scored.score == 0
    assert scored.flat_break is False


def test_short_history_is_not_scored() -> None:
    assert score_median_mad([1.0, 2.0], 9, min_points=8, absolute_floor=1) is None


def test_ewma_uses_only_prior_points() -> None:
    history = [10.0, 10.0, 10.0, 10.0]
    scored = score_ewma(history, 10, alpha=0.5, min_points=4, absolute_floor=1)
    assert scored is not None
    assert scored.center == 10
    assert scored.score == 0
    jumped = score_ewma(history, 40, alpha=0.5, min_points=4, absolute_floor=1)
    assert jumped is not None
    assert math.isinf(jumped.score)
    assert jumped.flat_break is True
