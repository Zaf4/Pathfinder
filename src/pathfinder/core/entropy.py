"""Spatial entropy of a swim, a Python port of the original Entropy.m (Maei et al. 2009).

The original Pathfinder computed this through MATLAB or Octave (Entropy.m, kept next to this file
for reference). This is a line-by-line port so no MATLAB/Octave install is needed.

    H = log(mean squared distance to the goal) + 0.5 * log(det(covariance of the positions))

Lower values mean a search that is tight and centred on the goal; higher values a spread-out
search away from it. Both terms are floored at 1e-10, as in Entropy.m, so a path that never moves
gives a finite number instead of minus infinity.
"""
from __future__ import annotations

import math
from typing import Iterable

import numpy as np

EPSILON = 1e-10


def entropy(xs: Iterable[float], ys: Iterable[float], goal_x: float, goal_y: float) -> float:
    """Entropy.m: positions (xs, ys) relative to the goal at (goal_x, goal_y). NaN if there are no positions."""
    x = np.asarray(list(xs), dtype=float).ravel()
    y = np.asarray(list(ys), dtype=float).ravel()
    if x.size == 0 or x.size != y.size:
        return math.nan
    dx = x - goal_x
    dy = y - goal_y
    # Entropy.m uses w = 1, so sw = 1 and every weighted mean is a plain mean (population moments).
    xm, ym = dx.mean(), dy.mean()
    xxm, yym, xym = (dx * dx).mean(), (dy * dy).mean(), (dx * dy).mean()
    sig = np.array([[xxm - xm ** 2, xym - xm * ym],
                    [xym - xm * ym, yym - ym ** 2]])
    eig = np.linalg.eigvals(sig)  # MATLAB eig(); the product of the two is det(sig)
    var_xy2 = float(np.real(eig[0] * eig[1]))
    mdist2 = float((dx * dx + dy * dy).mean())
    safe_aa = max(mdist2, EPSILON)
    safe_var = max(var_xy2, EPSILON)
    return 2 * 0.5 * math.log(safe_aa) + 2 * 0.5 * (1 / 2) * math.log(safe_var)


def trial_entropy(trial, goal_x: float, goal_y: float) -> float:
    """Entropy of every recorded position of a trial (the original passed the whole trial).

    Positions with a missing X or Y (empty cells read as NaN) are left out; MATLAB would refuse them.
    """
    pts = [(float(p.x), float(p.y)) for p in trial]
    pts = [(x, y) for x, y in pts if math.isfinite(x) and math.isfinite(y)]
    return entropy([x for x, _ in pts], [y for _, y in pts], goal_x, goal_y)
