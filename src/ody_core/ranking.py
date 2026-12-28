"""Pure UCB1 ranking formula matching docs/RANKING_ALGORITHM.md."""

from __future__ import annotations

import math


def compute_ucb1_score(
    *,
    reaction_count: int,
    display_count: int,
    total_display_count: int,
    exploration_factor: float = 1.0,
    strength_weight: float = 1.0,
) -> float:
    """Score = W * (x / n) + C * sqrt(ln(max(1, N)) / n)."""
    x = float(max(0, reaction_count))
    n = float(display_count) if display_count > 0 else 1.0
    big_n = float(max(1, total_display_count))
    exploitation = strength_weight * (x / n)
    exploration = exploration_factor * math.sqrt(math.log(big_n) / n)
    return exploitation + exploration
