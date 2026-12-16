"""Main and interaction effects of a two-level full factorial experiment.

For a 2^k design with factor levels coded -1 (low) and +1 (high), the effect of
a factor set E in replication i is::

    effect_i(E) = sum_s sign_s(E) * y_{s,i} / 2^(k-1)

where ``sign_s(E)`` is the product of the coded levels of the factors in E for
scenario s. A main effect is therefore mean(high) - mean(low); a two-factor
interaction is half the change in one factor's effect across the other's levels.

The experiment uses common random numbers: replication i of every scenario
shares the same seeds. ``effect_i`` is computed within one replication ID
(a paired contrast), and the effects of independent replication IDs are
independent, so a Student's t interval over ``effect_i`` is valid and much
narrower than comparing independent scenario means. Intervals come from
``inference.compute_confidence_interval``.

The default factors follow the Project 9 description and ``experiments.py``:
fleet 20/30, nearest/random dispatch and demand scale 0.8/1.2.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import combinations
from math import prod

from inference import ConfidenceIntervalSummary, compute_confidence_interval


@dataclass(frozen=True)
class Factor:
    name: str  # Attribute of the experiment scenario, e.g. "fleet_size".
    label: str
    low: object
    high: object

    def sign(self, level: object) -> int:
        """Coded level: -1 for ``low``, +1 for ``high``."""
        if level == self.low:
            return -1
        if level == self.high:
            return 1
        raise ValueError(f"{level!r} is not a level of factor {self.name!r}.")


FACTORS = (
    Factor("fleet_size", "Fleet size (20 -> 30)", 20, 30),
    Factor("dispatch_policy", "Dispatch (nearest -> random)", "nearest", "random"),
    Factor("demand_scale", "Demand (x0.8 -> x1.2)", 0.8, 1.2),
)


@dataclass(frozen=True)
class FactorEffect:
    """Estimated effect of one factor or interaction on one metric."""

    metric: str
    factors: tuple[str, ...]
    label: str
    estimate: float
    interval: ConfidenceIntervalSummary | None  # None below 2 paired replications.

    @property
    def order(self) -> int:
        return len(self.factors)

    @property
    def significant(self) -> bool | None:
        """True when the interval excludes zero; None without an interval."""
        if self.interval is None:
            return None
        return self.interval.ci_low > 0 or self.interval.ci_high < 0


def paired_values(results: Iterable, metric: str,
                  factors: Sequence[Factor] = FACTORS) -> dict[tuple, dict[int, float]]:
    """Map each scenario's coded signs to ``{replication_id: value}``.

    ``results`` holds objects with ``.scenario`` (factor attributes) and
    ``.replications`` (objects with ``replication_id`` and the metric). The
    design must contain every level combination exactly once.
    """
    table: dict[tuple, dict[int, float]] = {}
    for result in results:
        signs = tuple(f.sign(getattr(result.scenario, f.name)) for f in factors)
        if signs in table:
            raise ValueError(f"Duplicate design point {signs}.")
        table[signs] = {rep.replication_id: getattr(rep, metric)
                        for rep in result.replications
                        if getattr(rep, metric) is not None}
    if len(table) != 2 ** len(factors):
        raise ValueError(f"A full 2^{len(factors)} design needs {2 ** len(factors)} "
                         f"scenarios, got {len(table)}.")
    return table


def factor_effects(
    results: Iterable,
    metric: str,
    confidence: float = 0.95,
    factors: Sequence[Factor] = FACTORS,
) -> list[FactorEffect]:
    """All main effects and interactions, ordered by interaction order.

    Only replication IDs observed in every scenario are used (pairing).
    """
    table = paired_values(results, metric, factors)
    common_ids = sorted(set.intersection(*(set(values) for values in table.values())))
    divisor = 2 ** (len(factors) - 1)
    effects = []
    for order in range(1, len(factors) + 1):
        for subset in combinations(range(len(factors)), order):
            per_replication = [
                sum(prod(signs[j] for j in subset) * values[rep_id]
                    for signs, values in table.items()) / divisor
                for rep_id in common_ids
            ]
            interval = (compute_confidence_interval(per_replication, metric, confidence)
                        if len(per_replication) >= 2 else None)
            estimate = (interval.mean if interval is not None
                        else per_replication[0] if per_replication else float("nan"))
            effects.append(FactorEffect(
                metric=metric,
                factors=tuple(factors[j].name for j in subset),
                label=" x ".join(factors[j].label.split(" (")[0] for j in subset)
                if order > 1 else factors[subset[0]].label,
                estimate=estimate,
                interval=interval,
            ))
    return effects
