"""Robust baselines for one series.

The default score is the modified z-score of Iglewicz and Hoaglin (1993):

    modified_z = 0.6745 * (x - median) / MAD

``0.6745`` is the 0.75 quantile of the standard normal, so the score lines up
with an ordinary z-score when the series is roughly normal. MAD is the median
of ``|x_i - median|``. Only past buckets are the baseline. The bucket being
scored is not included in the median.

MAD is zero when every baseline point is the same value. That is the normal
shape of a quiet key. Dividing by zero is undefined, so a current value above
the median by at least the absolute floor is reported as an infinite score
with ``flat_break`` set. A current value at or below the median is not an alert.

EWMA is the other method. With smoothing constant ``alpha`` in ``(0, 1)`` the
state is updated in time order:

    mean_t = mean_{t-1} + alpha * (x_t - mean_{t-1})
    var_t = (1 - alpha) * (var_{t-1} + alpha * (x_t - mean_{t-1}) ** 2)

The score of a new point uses the mean and variance from before that point is
folded in: ``(x - mean) / sqrt(var)``. The same flat-baseline rule applies when
the variance is zero. The engine replays the stored window from scratch on
every check, so the score does not depend on how many times a bucket was
fetched.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass

CONSISTENCY = 0.6745


@dataclass(frozen=True)
class BaselineScore:
    score: float
    center: float
    scale: float
    points: int
    method: str
    flat_break: bool


@dataclass(frozen=True)
class EwmaState:
    mean: float
    var: float
    n: int


def score_median_mad(
    history: list[float],
    current: float,
    *,
    min_points: int,
    absolute_floor: float,
) -> BaselineScore | None:
    if len(history) < min_points:
        return None
    center = float(statistics.median(history))
    mad = float(statistics.median([abs(value - center) for value in history]))
    if mad > 0:
        score = CONSISTENCY * (current - center) / mad
        return BaselineScore(score, center, mad, len(history), "median_mad", False)
    flat_break = current > center and (current - center) >= absolute_floor
    score = math.inf if flat_break else 0.0
    return BaselineScore(score, center, 0.0, len(history), "median_mad", flat_break)


def score_ewma(
    history: list[float],
    current: float,
    *,
    alpha: float,
    min_points: int,
    absolute_floor: float,
) -> BaselineScore | None:
    """Replay ``history`` in order, then score ``current`` without folding it in."""
    if len(history) < min_points:
        return None
    state: EwmaState | None = None
    for value in history:
        state = _update_ewma(state, value, alpha)
    if state is None:
        return None
    scale = math.sqrt(state.var)
    if scale > 0:
        score = (current - state.mean) / scale
        flat_break = False
    else:
        flat_break = current > state.mean and (current - state.mean) >= absolute_floor
        score = math.inf if flat_break else 0.0
    return BaselineScore(score, state.mean, scale, state.n, "ewma", flat_break)


def _update_ewma(state: EwmaState | None, current: float, alpha: float) -> EwmaState:
    if state is None or state.n == 0:
        return EwmaState(mean=current, var=0.0, n=1)
    delta = current - state.mean
    mean = state.mean + alpha * delta
    var = (1.0 - alpha) * (state.var + alpha * delta * delta)
    return EwmaState(mean=mean, var=var, n=state.n + 1)
