"""Statistics for the event study, without a scipy dependency.

Significance is assessed by **permutation test** rather than a parametric
t-approximation. Two reasons: it needs no distributional assumption (event-window
abnormal returns are fat-tailed and clustered, so the normal-theory p-value would
be optimistic), and it avoids adding scipy to a project that otherwise runs on
requests + pandas.

Every function here returns the sample size alongside the statistic, because a
correlation without an ``n`` is not a result.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Sequence

#: Below this many paired observations, no correlation should be believed at all.
MIN_USEFUL_SAMPLE = 30


def mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def stdev(values: Sequence[float]) -> float:
    """Sample standard deviation (n-1)."""
    n = len(values)
    if n < 2:
        return 0.0
    mu = mean(values)
    return (sum((v - mu) ** 2 for v in values) / (n - 1)) ** 0.5


def ranks(values: Sequence[float]) -> list[float]:
    """Ranks with ties averaged, as Spearman requires."""
    ordered = sorted(range(len(values)), key=lambda i: values[i])
    result = [0.0] * len(values)
    position = 0
    while position < len(ordered):
        end = position
        while end + 1 < len(ordered) and values[ordered[end + 1]] == values[ordered[position]]:
            end += 1
        average_rank = (position + end) / 2 + 1
        for k in range(position, end + 1):
            result[ordered[k]] = average_rank
        position = end + 1
    return result


def pearson(xs: Sequence[float], ys: Sequence[float]) -> float:
    """Pearson correlation. Returns 0.0 when either series has no variance."""
    n = len(xs)
    if n < 2 or n != len(ys):
        return 0.0
    mx, my = mean(xs), mean(ys)
    numerator = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = sum((x - mx) ** 2 for x in xs) ** 0.5
    dy = sum((y - my) ** 2 for y in ys) ** 0.5
    if dx == 0 or dy == 0:
        return 0.0
    return numerator / (dx * dy)


def spearman(xs: Sequence[float], ys: Sequence[float]) -> float:
    """Rank correlation -- the right test for "does |score| order the moves?"."""
    if len(xs) < 2 or len(xs) != len(ys):
        return 0.0
    return pearson(ranks(xs), ranks(ys))


@dataclass(slots=True)
class Correlation:
    """A correlation with everything needed to judge it."""

    coefficient: float
    n: int
    p_value: float | None  # None when the sample is too small to permute usefully
    method: str = "spearman"
    permutations: int = 0

    @property
    def is_significant(self) -> bool:
        """At the conventional 5% level. Not a claim of economic significance."""
        return self.p_value is not None and self.p_value < 0.05

    @property
    def sample_is_adequate(self) -> bool:
        return self.n >= MIN_USEFUL_SAMPLE

    def verdict(self) -> str:
        """A plain-English reading that refuses to overstate the result."""
        if self.n < 2:
            return f"no result — only {self.n} paired observation(s)"
        if not self.sample_is_adequate:
            return (
                f"{self.method} rho = {self.coefficient:+.3f} on n={self.n} — "
                f"sample far too small to conclude anything (want n >= {MIN_USEFUL_SAMPLE}); "
                f"treat as a smoke test of the plumbing, not evidence of edge"
            )
        strength = (
            "no relationship"
            if abs(self.coefficient) < 0.1
            else "weak" if abs(self.coefficient) < 0.3
            else "moderate" if abs(self.coefficient) < 0.5
            else "strong"
        )
        significance = (
            "not statistically significant"
            if self.p_value is None or self.p_value >= 0.05
            else f"significant at p={self.p_value:.3f}"
        )
        return (
            f"{self.method} rho = {self.coefficient:+.3f} on n={self.n}: "
            f"{strength}, {significance}"
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "method": self.method,
            "coefficient": round(self.coefficient, 4),
            "n": self.n,
            "p_value": round(self.p_value, 4) if self.p_value is not None else None,
            "permutations": self.permutations,
            "significant_at_5pct": self.is_significant,
            "sample_is_adequate": self.sample_is_adequate,
            "verdict": self.verdict(),
        }


def correlate(
    xs: Sequence[float],
    ys: Sequence[float],
    *,
    method: str = "spearman",
    permutations: int = 2000,
    seed: int = 20260730,
) -> Correlation:
    """Correlate two series and permutation-test the result.

    The p-value is the fraction of random re-pairings whose correlation is at
    least as extreme as the observed one -- i.e. how easily this result could
    have arisen with no relationship at all. The seed is fixed so a reported
    p-value is reproducible.
    """
    n = len(xs)
    if n != len(ys):
        raise ValueError(f"series lengths differ: {n} vs {len(ys)}")

    statistic = spearman if method == "spearman" else pearson
    observed = statistic(xs, ys)

    if n < 4 or permutations <= 0:
        # Too few points for a permutation distribution to mean anything.
        return Correlation(observed, n, None, method, 0)

    rng = random.Random(seed)
    shuffled = list(ys)
    at_least_as_extreme = 0
    for _ in range(permutations):
        rng.shuffle(shuffled)
        if abs(statistic(xs, shuffled)) >= abs(observed) - 1e-12:
            at_least_as_extreme += 1
    # +1 smoothing so a p-value is never exactly 0 on a finite permutation set.
    p_value = (at_least_as_extreme + 1) / (permutations + 1)
    return Correlation(observed, n, p_value, method, permutations)
