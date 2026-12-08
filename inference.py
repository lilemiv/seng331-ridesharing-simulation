"""Statistical inference, replication sizing, and 8-scenario factor analysis."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, replace
import json
import math
from os import PathLike
from typing import Literal

from config import SimulationConfig
from replications import (
    METRIC_NAMES,
    ReplicationResult,
    run_replications,
)

try:
    from scipy import stats as _scipy_stats  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    _scipy_stats = None

BetaMode = Literal["relative", "absolute"]


@dataclass(frozen=True)
class ConfidenceIntervalSummary:
    """Point estimate, dispersion, and two-sided Student-t confidence interval."""

    metric: str
    n_valid: int
    n_missing: int
    mean: float
    std_dev: float
    std_error: float
    confidence_level: float
    df: int
    t_critical: float
    half_width: float
    ci_low: float
    ci_high: float


@dataclass(frozen=True)
class ReplicationSizingResult:
    """Required replications for target precision beta and updated CI summary."""

    metric: str
    mode: BetaMode
    beta: float
    alpha: float
    target_half_width: float
    initial_summary: ConfidenceIntervalSummary
    required_replications: int
    additional_replications: int
    updated_summary: ConfidenceIntervalSummary | None
    target_met: bool


@dataclass(frozen=True)
class ScenarioSpec:
    """One factor combination in a 2^3 design (fleet x dispatch x demand)."""

    name: str
    fleet_size: int
    dispatch_policy: str
    mean_interarrival_minutes: float
    demand_label: str  # e.g., "low" or "high"


@dataclass(frozen=True)
class ScenarioEvaluation:
    """Evaluated metrics and confidence intervals for a single scenario."""

    scenario: ScenarioSpec
    n_replications: int
    summaries: dict[str, ConfidenceIntervalSummary]


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for regularized incomplete beta function I_x(a, b)."""
    max_iter = 200
    eps = 3.0e-14
    fpmin = 1.0e-300

    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d

    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c

        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break

    return h


def _student_t_cdf(t_val: float, df: int) -> float:
    """Two-tailed/one-tailed Student-t CDF for df >= 1."""
    if df < 1:
        raise ValueError("Degrees of freedom df must be >= 1.")
    if math.isnan(t_val):
        raise ValueError("t_val must not be NaN.")
    if math.isinf(t_val):
        return 1.0 if t_val > 0 else 0.0

    x = df / (df + t_val * t_val)
    lgamma_half = math.lgamma(0.5)
    log_beta = math.lgamma(0.5 * df) + lgamma_half - math.lgamma(0.5 * df + 0.5)
    prefix = math.exp(0.5 * df * math.log(x) + 0.5 * math.log(1.0 - x) - log_beta)
    if x < (df + 1.0) / (df + 2.0):
        ibeta = prefix * _betacf(0.5 * df, 0.5, x) / (0.5 * df)
    else:
        ibeta = 1.0 - prefix * _betacf(0.5, 0.5 * df, 1.0 - x) / 0.5

    p_right_tail = 0.5 * ibeta
    return (1.0 - p_right_tail) if t_val >= 0.0 else p_right_tail


def student_t_ppf(prob: float, df: int) -> float:
    """Inverse CDF (quantile) of Student's t distribution for 0 < prob < 1."""
    if not (0.0 < prob < 1.0):
        raise ValueError("prob must be strictly between 0 and 1.")
    if df < 1:
        raise ValueError("df must be >= 1.")

    if _scipy_stats is not None:
        return float(_scipy_stats.t.ppf(prob, df=df))

    if abs(prob - 0.5) < 1e-15:
        return 0.0

    # Normal quantile initial guess (Acklam rational approximation)
    sign = 1.0 if prob >= 0.5 else -1.0
    p = prob if prob >= 0.5 else 1.0 - prob
    z = math.sqrt(-2.0 * math.log(1.0 - p)) if p > 0.5 else 0.0
    if p <= 0.5:
        q = p - 0.5
        r = q * q
        z = (
            q
            * (
                ((-25.441060496373678 * r + 41.39119773534647) * r - 18.615000625294405) * r
                + 2.506628277459239
            )
            / (
                (((3.1308290983301863 * r - 21.062241018269154) * r + 23.08336743743346) * r - 8.473510930905446)
                * r
                + 1.0
            )
        )
    else:
        q = math.sqrt(-2.0 * math.log(1.0 - p))
        z = (
            ((0.03374724839869985 * q + 0.9761690190917186) * q + 0.16079797149182047) * q
            + 2.7643881033386314
        ) / (
            (0.0038405729373609 * q + 0.3951896511919) * q + 1.0
        )

    # Cornish-Fisher expansion to refine starting point for Student-t
    g1 = (z**3 + z) / (4.0 * df)
    x = sign * (z + g1)

    lo, hi = -100.0, 100.0
    for _ in range(80):
        cdf_val = _student_t_cdf(x, df)
        diff = cdf_val - prob
        if abs(diff) < 1e-12:
            break
        if diff < 0.0:
            lo = x
        else:
            hi = x
        # Derivative approximation via central difference
        eps = 1e-6 * max(1.0, abs(x))
        pdf_est = (_student_t_cdf(x + eps, df) - _student_t_cdf(x - eps, df)) / (2.0 * eps)
        if pdf_est > 1e-15:
            cand = x - diff / pdf_est
            if lo < cand < hi:
                x = cand
                continue
        x = 0.5 * (lo + hi)

    return x


def extract_metric_values(
    results: Iterable[ReplicationResult], metric: str
) -> tuple[list[float], int]:
    """Extract non-None numeric metric values and count missing (None) runs."""
    if metric not in METRIC_NAMES:
        raise ValueError(f"Unknown metric '{metric}'. Expected one of {METRIC_NAMES}.")

    values: list[float] = []
    missing = 0
    for item in results:
        raw = getattr(item, metric)
        if raw is None:
            missing += 1
        else:
            val = float(raw)
            if not math.isfinite(val):
                raise ValueError(f"Non-finite value '{val}' encountered for metric '{metric}'.")
            values.append(val)
    return values, missing


def compute_confidence_interval(
    values: Sequence[float],
    metric: str = "avg_queue_delay",
    confidence_level: float = 0.95,
    n_missing: int = 0,
) -> ConfidenceIntervalSummary:
    """Compute mean, sample std dev, standard error, and Student-t CI."""
    if not (0.0 < confidence_level < 1.0):
        raise ValueError("confidence_level must be strictly between 0 and 1.")
    n = len(values)
    if n < 2:
        raise ValueError("At least 2 observations are required for sample std and Student-t CI.")

    cleaned = [float(v) for v in values]
    if any(not math.isfinite(v) for v in cleaned):
        raise ValueError("All sample values must be finite numbers.")

    mean = sum(cleaned) / n
    sq_diff_sum = sum((x - mean) ** 2 for x in cleaned)
    variance = sq_diff_sum / (n - 1)
    std_dev = math.sqrt(variance)
    std_error = std_dev / math.sqrt(n)
    df = n - 1
    tail_prob = 1.0 - (1.0 - confidence_level) / 2.0
    t_crit = student_t_ppf(tail_prob, df=df)
    half_width = t_crit * std_error

    return ConfidenceIntervalSummary(
        metric=metric,
        n_valid=n,
        n_missing=n_missing,
        mean=mean,
        std_dev=std_dev,
        std_error=std_error,
        confidence_level=confidence_level,
        df=df,
        t_critical=t_crit,
        half_width=half_width,
        ci_low=mean - half_width,
        ci_high=mean + half_width,
    )


def summarize_metric_from_results(
    results: Sequence[ReplicationResult],
    metric: str,
    confidence_level: float = 0.95,
) -> ConfidenceIntervalSummary:
    """Compute CI summary for a single metric across replications."""
    values, missing = extract_metric_values(results, metric)
    return compute_confidence_interval(
        values=values,
        metric=metric,
        confidence_level=confidence_level,
        n_missing=missing,
    )


def queue_delay_confidence_interval(
    results: Sequence[ReplicationResult],
    confidence_level: float = 0.95,
) -> ConfidenceIntervalSummary:
    """Convenience wrapper for average delay across all queues ('avg_queue_delay')."""
    return summarize_metric_from_results(
        results=results,
        metric="avg_queue_delay",
        confidence_level=confidence_level,
    )


def required_replications_for_beta(
    summary: ConfidenceIntervalSummary,
    beta: float,
    mode: BetaMode = "relative",
) -> tuple[float, int, int]:
    """Compute target half-width, required total replications, and additional runs needed.

    In 'relative' mode, target half-width is ``beta * abs(mean)``.
    In 'absolute' mode, target half-width is ``beta`` in the metric's own unit.
    """
    if not math.isfinite(beta) or beta <= 0.0:
        raise ValueError("beta must be a positive finite number.")
    if mode == "relative":
        target_hw = beta * abs(summary.mean)
        if target_hw <= 0.0:
            raise ValueError(
                f"Relative target half-width is {target_hw} (mean={summary.mean}); "
                "use mode='absolute' when sample mean is zero."
            )
    elif mode == "absolute":
        target_hw = float(beta)
    else:
        raise ValueError("mode must be 'relative' or 'absolute'.")

    # Using h ~ t * s / sqrt(N), scaling from current n_valid: N >= n * (h_curr / h_target)^2
    scaled_n = summary.n_valid * ((summary.half_width / target_hw) ** 2)
    req_n = max(summary.n_valid, math.ceil(scaled_n))
    add_n = max(0, req_n - summary.n_valid)
    return target_hw, req_n, add_n


def sizing_and_update(
    initial_results: Sequence[ReplicationResult],
    metric: str = "avg_queue_delay",
    beta: float = 0.05,
    mode: BetaMode = "relative",
    confidence_level: float = 0.95,
    config: SimulationConfig | None = None,
    master_seed: int = 12345,
    max_replications: int | None = None,
) -> ReplicationSizingResult:
    """Compute required replications from beta, optionally run extra IDs, and update CI."""
    if not initial_results:
        raise ValueError("initial_results must not be empty.")

    init_summary = summarize_metric_from_results(
        results=initial_results,
        metric=metric,
        confidence_level=confidence_level,
    )
    target_hw, req_n, add_n = required_replications_for_beta(
        summary=init_summary,
        beta=beta,
        mode=mode,
    )

    if max_replications is not None:
        if max_replications < init_summary.n_valid:
            raise ValueError("max_replications must be >= initial valid replications.")
        req_n = min(req_n, max_replications)
        add_n = max(0, req_n - len(initial_results))

    combined: list[ReplicationResult] = list(initial_results)
    updated_summary: ConfidenceIntervalSummary | None = None

    if add_n > 0 and config is not None:
        next_start_id = max(r.replication_id for r in combined) + 1
        extra = run_replications(
            config=config,
            n_replications=add_n,
            master_seed=master_seed,
            start_id=next_start_id,
        )
        combined.extend(extra)
        updated_summary = summarize_metric_from_results(
            results=combined,
            metric=metric,
            confidence_level=confidence_level,
        )
    elif add_n == 0:
        updated_summary = init_summary

    active_hw = (
        updated_summary.half_width if updated_summary is not None else init_summary.half_width
    )
    return ReplicationSizingResult(
        metric=metric,
        mode=mode,
        beta=beta,
        alpha=1.0 - confidence_level,
        target_half_width=target_hw,
        initial_summary=init_summary,
        required_replications=req_n,
        additional_replications=add_n,
        updated_summary=updated_summary,
        target_met=active_hw <= target_hw,
    )


def default_eight_scenarios(
    low_fleet: int = 5,
    high_fleet: int = 40,
    policies: tuple[str, str] = ("random", "nearest"),
    low_demand_interarrival: float = 1.5,
    high_demand_interarrival: float = 0.25,
) -> list[ScenarioSpec]:
    """Generate 8 scenarios (2 fleet sizes x 2 dispatch policies x 2 demand levels)."""
    p1, p2 = policies
    return [
        ScenarioSpec("S1_fleet5_random_lowD", low_fleet, p1, low_demand_interarrival, "low"),
        ScenarioSpec("S2_fleet5_random_highD", low_fleet, p1, high_demand_interarrival, "high"),
        ScenarioSpec("S3_fleet5_nearest_lowD", low_fleet, p2, low_demand_interarrival, "low"),
        ScenarioSpec("S4_fleet5_nearest_highD", low_fleet, p2, high_demand_interarrival, "high"),
        ScenarioSpec("S5_fleet40_random_lowD", high_fleet, p1, low_demand_interarrival, "low"),
        ScenarioSpec("S6_fleet40_random_highD", high_fleet, p1, high_demand_interarrival, "high"),
        ScenarioSpec("S7_fleet40_nearest_lowD", high_fleet, p2, low_demand_interarrival, "low"),
        ScenarioSpec("S8_fleet40_nearest_highD", high_fleet, p2, high_demand_interarrival, "high"),
    ]
    


def analyze_eight_scenarios(
    base_config: SimulationConfig,
    n_replications: int = 15,
    master_seed: int = 12345,
    confidence_level: float = 0.95,
    scenarios: Sequence[ScenarioSpec] | None = None,
) -> list[ScenarioEvaluation]:
    """Run and summarize confidence intervals across all 8 scenarios."""
    spec_list = list(scenarios) if scenarios is not None else default_eight_scenarios()
    if len(spec_list) != 8:
        raise ValueError("Expected exactly 8 scenarios.")

    evaluations: list[ScenarioEvaluation] = []
    for idx, spec in enumerate(spec_list):
        cfg = replace(
            base_config,
            fleet_size=spec.fleet_size,
            dispatch_policy=spec.dispatch_policy,
            mean_interarrival_minutes=spec.mean_interarrival_minutes,
        )
        runs = run_replications(
            config=cfg,
            n_replications=n_replications,
            master_seed=master_seed + 100_000 * idx,
            start_id=0,
        )
        summaries = {
            metric: summarize_metric_from_results(
                results=runs,
                metric=metric,
                confidence_level=confidence_level,
            )
            for metric in METRIC_NAMES
        }
        evaluations.append(
            ScenarioEvaluation(
                scenario=spec,
                n_replications=n_replications,
                summaries=summaries,
            )
        )
    return evaluations


def factor_main_effects(
    evaluations: Sequence[ScenarioEvaluation],
    metric: str = "avg_queue_delay",
) -> dict[str, dict[str, float]]:
    """Compute average metric values across levels of fleet, policy, and demand."""
    by_fleet: dict[str, list[float]] = {}
    by_policy: dict[str, list[float]] = {}
    by_demand: dict[str, list[float]] = {}

    for ev in evaluations:
        mean_val = ev.summaries[metric].mean
        by_fleet.setdefault(f"fleet_{ev.scenario.fleet_size}", []).append(mean_val)
        by_policy.setdefault(f"policy_{ev.scenario.dispatch_policy}", []).append(mean_val)
        by_demand.setdefault(f"demand_{ev.scenario.demand_label}", []).append(mean_val)

    def _avg_map(grouped: dict[str, list[float]]) -> dict[str, float]:
        return {k: (sum(v) / len(v)) for k, v in grouped.items()}

    return {
        "fleet_size": _avg_map(by_fleet),
        "dispatch_policy": _avg_map(by_policy),
        "demand_level": _avg_map(by_demand),
    }


def export_scenario_report_json(
    evaluations: Sequence[ScenarioEvaluation],
    output_path: str | PathLike[str],
) -> None:
    """Serialize 8-scenario evaluation results to UTF-8 JSON."""
    payload = [
        {
            "scenario": asdict(ev.scenario),
            "n_replications": ev.n_replications,
            "summaries": {k: asdict(v) for k, v in ev.summaries.items()},
        }
        for ev in evaluations
    ]
    with open(output_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, allow_nan=False)
        fh.write("\n")