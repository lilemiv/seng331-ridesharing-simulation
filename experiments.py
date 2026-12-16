"""2x2x2 fleet/policy/demand experiment built on replications.run_replications.

Run ``python experiments.py --replications 10 --seed 12345 --beta 0.1``.

1. Pilot: ``--replications`` replications of every scenario.
2. Beta planning (``inference.required_replications_for_beta``, absolute
   mode): for the queue delay (``--beta-metric``, default ``avg_waiting_time``)
   find the replications each scenario needs for a confidence-interval
   half-width of at most ``--beta`` minutes, extend every scenario to the
   largest requirement with new replication IDs, re-check with the updated
   standard deviations and repeat until every scenario meets beta (or
   ``--max-replications`` is reached).
   ``--skip-beta`` keeps only the pilot.
3. Confidence intervals for every metric (pilot and adjusted/final), and main
   and interaction effects of the three factors (``factor_analysis``).

Files written to ``--output-dir`` (default ``results/``):
``experiment_replications.csv``, ``experiment_summary.csv`` (mean, sample std,
n), ``experiment_confidence_intervals.csv``, ``replication_plan.csv`` and
``factor_effects.csv``; ``--figures`` also saves PNG plots under ``figures/``.
"""

import argparse
import csv
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from itertools import product
from os import PathLike
from pathlib import Path
from statistics import fmean, stdev

from config import SimulationConfig
from factor_analysis import FactorEffect, factor_effects
from inference import (
    ConfidenceIntervalSummary,
    compute_confidence_interval,
    extract_metric_values,
    required_replications_for_beta,
)
from replications import (
    CSV_COLUMNS as REPLICATION_COLUMNS,
    METRIC_NAMES,
    ReplicationResult,
    replication_csv_row,
    run_replications,
)
from scenarios import (
    EXPERIMENT_DURATION_MINUTES,
    EXPERIMENT_WARMUP_MINUTES,
    get_experiment_config,
)


FLEET_SIZES = (20, 30)
DISPATCH_POLICIES = ("nearest", "random")
DEMAND_SCALES = (0.8, 1.2)
EXPERIMENT_PICKUP_MODE = "distance_aware"

BETA_METRIC = "avg_waiting_time"  # Average delay in the (single) waiting queue.
DEFAULT_BETA = 0.1  # Minutes: target confidence-interval half-width.
DEFAULT_CONFIDENCE = 0.95
DEFAULT_MAX_REPLICATIONS = 1000

SCENARIO_COLUMNS = ("scenario", "fleet_size", "dispatch_policy", "demand_scale")
REPLICATION_CSV_COLUMNS = (*SCENARIO_COLUMNS, *REPLICATION_COLUMNS)
SUMMARY_COLUMNS = (
    *SCENARIO_COLUMNS,
    "mean_interarrival_minutes",
    "replications",
    *(f"{metric}_{stat}" for metric in METRIC_NAMES for stat in ("mean", "std", "n")),
)


@dataclass(frozen=True)
class ExperimentScenario:
    fleet_size: int
    dispatch_policy: str
    demand_scale: float

    @property
    def name(self) -> str:
        return f"fleet{self.fleet_size}_{self.dispatch_policy}_demand{self.demand_scale:g}"

    def configure(self, base: SimulationConfig) -> SimulationConfig:
        """Scale the arrival rate: the mean interarrival time is divided by the scale."""
        return replace(
            base,
            fleet_size=self.fleet_size,
            dispatch_policy=self.dispatch_policy,
            mean_interarrival_minutes=base.mean_interarrival_minutes / self.demand_scale,
        )


@dataclass(frozen=True)
class ScenarioResult:
    scenario: ExperimentScenario
    config: SimulationConfig
    replications: tuple[ReplicationResult, ...]


def experiment_base_config(**overrides) -> SimulationConfig:
    """480 minutes, 60-minute warm-up and distance-aware pickup.

    Under uniform pickup the driver identity never affects timing, so nearest and
    random dispatch produce identical metrics; distance-aware pickup is what lets
    the policy factor matter.
    """
    return get_experiment_config(**{"pickup_mode": EXPERIMENT_PICKUP_MODE, **overrides})


def full_factorial_design() -> tuple[ExperimentScenario, ...]:
    return tuple(ExperimentScenario(*levels)
                 for levels in product(FLEET_SIZES, DISPATCH_POLICIES, DEMAND_SCALES))


def run_experiment(
    n_replications: int,
    master_seed: int = 12345,
    base_config: SimulationConfig | None = None,
    start_id: int = 0,
) -> list[ScenarioResult]:
    """Run every design point with the same replication IDs and seed bundles.

    Common random numbers: all scenarios share ``master_seed`` and ``start_id``,
    so replication ``i`` of every scenario starts from the same eight stream
    seeds. Because each random input has its own stream, customers see the same
    patience, pickup and destination draws, and scaled demand rescales the same
    arrival draws. This positively correlates the scenarios and makes paired
    differences between them less noisy than independent seeds would. Within a
    scenario the replications remain independent; across scenarios they are
    deliberately not, so comparisons should be paired by replication ID.

    ``base_config`` defaults to ``experiment_base_config()``; its fleet size,
    policy and interarrival mean are overridden by each scenario.
    """
    base = experiment_base_config() if base_config is None else base_config
    results = []
    for scenario in full_factorial_design():
        config = scenario.configure(base)
        rows = run_replications(config, n_replications, master_seed, start_id)
        results.append(ScenarioResult(scenario, config, tuple(rows)))
    return results


@dataclass(frozen=True)
class ScenarioPlan:
    """Pilot interval, the replications it asked for, and the adjusted interval."""

    scenario: ExperimentScenario
    beta: float
    pilot_interval: ConfidenceIntervalSummary
    required_from_pilot: int
    final_interval: ConfidenceIntervalSummary

    @property
    def meets_beta(self) -> bool:
        return self.final_interval.half_width <= self.beta


@dataclass(frozen=True)
class PlannedExperiment:
    """Pilot results, beta-adjusted final results and the per-scenario plans."""

    metric: str
    beta: float
    confidence: float
    pilot: tuple[ScenarioResult, ...]
    final: tuple[ScenarioResult, ...]
    plans: tuple[ScenarioPlan, ...]
    rounds: int  # Extension rounds performed after the pilot.

    @property
    def final_replications(self) -> int:
        return len(self.final[0].replications)


def _metric_values(result: ScenarioResult, metric: str) -> list[float]:
    return extract_metric_values(result.replications, metric)[0]


def _interval(result: ScenarioResult, metric: str,
              confidence: float) -> ConfidenceIntervalSummary:
    values, missing = extract_metric_values(result.replications, metric)
    return compute_confidence_interval(values, metric, confidence, missing)


def _required(result: ScenarioResult, metric: str, beta: float, confidence: float) -> int:
    """Replications needed for an absolute half-width of at most ``beta``."""
    return required_replications_for_beta(_interval(result, metric, confidence), beta,
                                          mode="absolute")[1]


def extend_replications(
    results: Sequence[ScenarioResult], n_total: int, master_seed: int, start_id: int = 0
) -> list[ScenarioResult]:
    """Grow every scenario to ``n_total`` replications with the next unused IDs.

    New replications keep common random numbers across scenarios.
    """
    extended = []
    for result in results:
        have = len(result.replications)
        if n_total > have:
            extra = run_replications(result.config, n_total - have, master_seed,
                                     start_id + have)
            result = ScenarioResult(result.scenario, result.config,
                                    result.replications + tuple(extra))
        extended.append(result)
    return extended


def run_planned_experiment(
    pilot_replications: int,
    beta: float = DEFAULT_BETA,
    metric: str = BETA_METRIC,
    confidence: float = DEFAULT_CONFIDENCE,
    master_seed: int = 12345,
    base_config: SimulationConfig | None = None,
    start_id: int = 0,
    max_replications: int = DEFAULT_MAX_REPLICATIONS,
    max_rounds: int = 20,
) -> PlannedExperiment:
    """Pilot, beta-based replication count, then adjusted confidence intervals.

    Each round asks ``inference.required_replications_for_beta`` (absolute
    mode: ``beta`` is the target half-width in the metric's units) how many
    replications every scenario needs with its current interval, and extends
    all scenarios to the largest answer (a balanced design keeps the factor
    analysis paired). It stops when every scenario meets ``beta``, when
    ``max_replications`` is reached or after ``max_rounds`` rounds.
    """
    if metric not in METRIC_NAMES:
        raise ValueError(f"Unknown metric {metric!r}; choose from {', '.join(METRIC_NAMES)}.")
    if isinstance(pilot_replications, bool) or not isinstance(pilot_replications, int) \
            or pilot_replications < 2:
        raise ValueError("Beta planning needs a pilot of at least 2 replications.")
    if isinstance(beta, bool) or not isinstance(beta, (int, float)) or not beta > 0 \
            or beta == float("inf"):
        raise ValueError("beta must be a positive finite number.")
    if max_replications < pilot_replications:
        raise ValueError("max_replications must be at least the pilot size.")
    pilot = run_experiment(pilot_replications, master_seed, base_config, start_id)
    pilot_required = [_required(result, metric, beta, confidence) for result in pilot]
    current = list(pilot)
    rounds = 0
    while rounds < max_rounds:
        target = min(max_replications,
                     max(_required(result, metric, beta, confidence) for result in current))
        if target <= len(current[0].replications):
            break
        current = extend_replications(current, target, master_seed, start_id)
        rounds += 1
    plans = tuple(
        ScenarioPlan(result.scenario, float(beta), _interval(pilot_result, metric, confidence),
                     required, _interval(result, metric, confidence))
        for result, pilot_result, required in zip(current, pilot, pilot_required)
    )
    return PlannedExperiment(metric, float(beta), confidence, tuple(pilot), tuple(current),
                             plans, rounds)


def _scenario_fields(scenario: ExperimentScenario) -> dict[str, object]:
    return {
        "scenario": scenario.name,
        "fleet_size": scenario.fleet_size,
        "dispatch_policy": scenario.dispatch_policy,
        "demand_scale": scenario.demand_scale,
    }


def summarize(result: ScenarioResult) -> dict[str, object]:
    """Mean, sample standard deviation and n of each metric, skipping None values.

    The standard deviation is None when fewer than two values are available.
    """
    row = {
        **_scenario_fields(result.scenario),
        "mean_interarrival_minutes": result.config.mean_interarrival_minutes,
        "replications": len(result.replications),
    }
    for metric in METRIC_NAMES:
        values = [value for rep in result.replications
                  if (value := getattr(rep, metric)) is not None]
        row[f"{metric}_mean"] = fmean(values) if values else None
        row[f"{metric}_std"] = stdev(values) if len(values) > 1 else None
        row[f"{metric}_n"] = len(values)
    return row


def export_experiment_replications(
    results: Iterable[ScenarioResult], output_path: str | PathLike[str]
) -> None:
    with open(output_path, "w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=REPLICATION_CSV_COLUMNS)
        writer.writeheader()
        for result in results:
            scenario = _scenario_fields(result.scenario)
            for rep in result.replications:
                writer.writerow({**scenario, **replication_csv_row(rep)})


def export_experiment_summary(
    results: Iterable[ScenarioResult], output_path: str | PathLike[str]
) -> None:
    with open(output_path, "w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=SUMMARY_COLUMNS)
        writer.writeheader()
        writer.writerows(summarize(result) for result in results)


CI_COLUMNS = (
    "stage", *SCENARIO_COLUMNS, "metric", "confidence", "n", "mean", "std", "std_error",
    "df", "t_critical", "lower", "upper", "half_width",
)
PLAN_COLUMNS = (
    *SCENARIO_COLUMNS, "metric", "beta", "confidence", "pilot_n", "pilot_mean", "pilot_std",
    "pilot_half_width", "required_n_from_pilot", "final_n", "final_mean", "final_lower",
    "final_upper", "final_half_width", "meets_beta",
)
EFFECT_COLUMNS = (
    "metric", "effect", "factors", "order", "estimate", "n", "std_error", "lower", "upper",
    "half_width", "significant",
)


_INTERVAL_FIELDS = {  # CSV column -> ConfidenceIntervalSummary attribute.
    "n": "n_valid", "mean": "mean", "std": "std_dev", "std_error": "std_error", "df": "df",
    "t_critical": "t_critical", "lower": "ci_low", "upper": "ci_high",
    "half_width": "half_width",
}


def _interval_fields(interval: ConfidenceIntervalSummary | None) -> dict[str, object]:
    if interval is None:
        return dict.fromkeys(_INTERVAL_FIELDS)
    return {column: getattr(interval, name) for column, name in _INTERVAL_FIELDS.items()}


def confidence_interval_rows(
    results: Iterable[ScenarioResult], stage: str, confidence: float = DEFAULT_CONFIDENCE
) -> list[dict[str, object]]:
    """One row per scenario and metric; blank statistics below 2 observations."""
    rows = []
    for result in results:
        for metric in METRIC_NAMES:
            values = _metric_values(result, metric)
            interval = (_interval(result, metric, confidence)
                        if len(values) >= 2 else None)
            rows.append({"stage": stage, **_scenario_fields(result.scenario),
                         "metric": metric, "confidence": confidence,
                         **_interval_fields(interval),
                         **({"n": len(values)} if interval is None else {})})
    return rows


def replication_plan_rows(planned: PlannedExperiment) -> list[dict[str, object]]:
    rows = []
    for plan in planned.plans:
        pilot, final = plan.pilot_interval, plan.final_interval
        rows.append({
            **_scenario_fields(plan.scenario), "metric": planned.metric,
            "beta": plan.beta, "confidence": planned.confidence,
            "pilot_n": pilot.n_valid, "pilot_mean": pilot.mean,
            "pilot_std": pilot.std_dev, "pilot_half_width": pilot.half_width,
            "required_n_from_pilot": plan.required_from_pilot, "final_n": final.n_valid,
            "final_mean": final.mean, "final_lower": final.ci_low, "final_upper": final.ci_high,
            "final_half_width": final.half_width, "meets_beta": plan.meets_beta,
        })
    return rows


def all_factor_effects(
    results: Sequence[ScenarioResult], confidence: float = DEFAULT_CONFIDENCE
) -> list[FactorEffect]:
    """Main and interaction effects of every metric (paired by replication ID)."""
    return [effect for metric in METRIC_NAMES
            for effect in factor_effects(results, metric, confidence)]


def factor_effect_rows(effects: Iterable[FactorEffect]) -> list[dict[str, object]]:
    rows = []
    for effect in effects:
        interval = effect.interval
        rows.append({
            "metric": effect.metric, "effect": effect.label,
            "factors": "*".join(effect.factors), "order": effect.order,
            "estimate": effect.estimate,
            "n": None if interval is None else interval.n_valid,
            "std_error": None if interval is None else interval.std_error,
            "lower": None if interval is None else interval.ci_low,
            "upper": None if interval is None else interval.ci_high,
            "half_width": None if interval is None else interval.half_width,
            "significant": effect.significant,
        })
    return rows


def _write_rows(path: str | PathLike[str], columns: Sequence[str],
                rows: Iterable[dict[str, object]]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def format_summary(results: Iterable[ScenarioResult]) -> str:
    header = (f"{'scenario':<26}{'n':>4}{'queue delay':>16}{'wait (all)':>16}"
              f"{'time in sys':>16}"
              f"{'Lq':>14}{'L':>16}{'util %':>16}{'abandon %':>15}")
    lines = [header, "-" * len(header)]

    def cell(row, metric, scale=1.0, width=16, digits=2):
        mean, std = row[f"{metric}_mean"], row[f"{metric}_std"]
        if mean is None:
            return f"{'n/a':>{width}}"
        spread = "" if std is None else f" ({std * scale:.{digits}f})"
        return f"{mean * scale:.{digits}f}{spread}".rjust(width)

    for result in results:
        row = summarize(result)
        lines.append(
            f"{row['scenario']:<26}{row['replications']:>4}"
            + cell(row, "avg_queue_delay")
            + cell(row, "avg_waiting_time")
            + cell(row, "avg_time_in_system")
            + cell(row, "time_avg_queue_length", width=14)
            + cell(row, "time_avg_number_in_system")
            + cell(row, "driver_utilization", 100)
            + cell(row, "abandonment_rate", 100, width=15)
        )
    return "\n".join(lines)


def format_plan(planned: PlannedExperiment) -> str:
    lines = [f"{'scenario':<26}{'pilot n':>9}{'pilot hw':>10}{'needed':>8}"
             f"{'final n':>9}{'mean':>9}{'95% CI' if planned.confidence == 0.95 else 'CI':>20}"
             f"{'hw':>8}"]
    lines.append("-" * len(lines[0]))
    for plan in planned.plans:
        pilot, final = plan.pilot_interval, plan.final_interval
        ci = f"[{final.ci_low:.3f}, {final.ci_high:.3f}]"
        lines.append(f"{plan.scenario.name:<26}{pilot.n_valid:>9}{pilot.half_width:>10.3f}"
                     f"{plan.required_from_pilot:>8}{final.n_valid:>9}{final.mean:>9.3f}"
                     f"{ci:>20}{final.half_width:>8.3f}")
    return "\n".join(lines)


def format_effects(effects: Iterable[FactorEffect], metric: str) -> str:
    lines = [f"{'effect':<34}{'estimate':>10}{'CI':>24}  significant"]
    lines.append("-" * len(lines[0]))
    for effect in effects:
        if effect.metric != metric:
            continue
        interval = effect.interval
        ci = "n/a" if interval is None else f"[{interval.ci_low:.3f}, {interval.ci_high:.3f}]"
        flag = {True: "yes", False: "no", None: "n/a"}[effect.significant]
        lines.append(f"{effect.label:<34}{effect.estimate:>10.3f}{ci:>24}  {flag}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> list[ScenarioResult]:
    parser = argparse.ArgumentParser(description="Run the 2x2x2 dispatch experiment.")
    parser.add_argument("--replications", type=int, default=10,
                        help="pilot replications per scenario")
    parser.add_argument("--seed", type=int, default=12345, help="master seed (>= 0)")
    parser.add_argument("--start-id", type=int, default=0)
    parser.add_argument("--duration", type=float, default=EXPERIMENT_DURATION_MINUTES)
    parser.add_argument("--warmup", type=float, default=EXPERIMENT_WARMUP_MINUTES)
    parser.add_argument("--pickup-mode", choices=("distance_aware", "uniform"),
                        default=EXPERIMENT_PICKUP_MODE)
    parser.add_argument("--output-dir", type=Path, default=Path("results"))
    parser.add_argument("--confidence", type=float, default=DEFAULT_CONFIDENCE)
    parser.add_argument("--beta", type=float, default=DEFAULT_BETA,
                        help="target CI half-width of --beta-metric, in its units")
    parser.add_argument("--beta-metric", choices=METRIC_NAMES, default=BETA_METRIC)
    parser.add_argument("--max-replications", type=int, default=DEFAULT_MAX_REPLICATIONS)
    parser.add_argument("--skip-beta", action="store_true",
                        help="run only the pilot, without beta planning")
    parser.add_argument("--figures", action="store_true",
                        help="also save PNG figures under OUTPUT_DIR/figures")
    args = parser.parse_args(argv)

    planned = None
    try:
        base = experiment_base_config(duration_minutes=args.duration,
                                      warmup_minutes=args.warmup,
                                      pickup_mode=args.pickup_mode)
        if args.skip_beta:
            results = run_experiment(args.replications, args.seed, base, args.start_id)
            ci_rows = confidence_interval_rows(results, "final", args.confidence)
        else:
            planned = run_planned_experiment(
                args.replications, args.beta, args.beta_metric, args.confidence,
                args.seed, base, args.start_id, args.max_replications)
            results = list(planned.final)
            ci_rows = (confidence_interval_rows(planned.pilot, "pilot", args.confidence)
                       + confidence_interval_rows(results, "final", args.confidence))
        effects = (all_factor_effects(results, args.confidence)
                   if len(results[0].replications) >= 2 else [])
    except ValueError as error:
        parser.error(str(error))

    out = args.output_dir
    out.mkdir(parents=True, exist_ok=True)
    export_experiment_replications(results, out / "experiment_replications.csv")
    export_experiment_summary(results, out / "experiment_summary.csv")
    _write_rows(out / "experiment_confidence_intervals.csv", CI_COLUMNS, ci_rows)
    _write_rows(out / "factor_effects.csv", EFFECT_COLUMNS, factor_effect_rows(effects))
    written = ["experiment_replications.csv", "experiment_summary.csv",
               "experiment_confidence_intervals.csv", "factor_effects.csv"]
    if planned is not None:
        _write_rows(out / "replication_plan.csv", PLAN_COLUMNS, replication_plan_rows(planned))
        written.append("replication_plan.csv")
    if args.figures:
        from experiment_plots import save_experiment_figures  # Imports matplotlib.
        written += save_experiment_figures(results, effects, out / "figures",
                                           args.beta_metric, args.confidence)

    n_final = len(results[0].replications)
    print(f"{len(results)} scenarios x {n_final} replications "
          f"(pilot {args.replications}), master seed {args.seed}, "
          f"horizon {base.duration_minutes:g} min, warm-up {base.warmup_minutes:g} min, "
          f"{base.pickup_mode} pickup")
    print("Values are mean (sample std) across replications.\n")
    print(format_summary(results))
    if planned is not None:
        print(f"\nReplication plan for {planned.metric}: beta = {planned.beta:g} "
              f"(CI half-width), confidence {planned.confidence:.0%}, "
              f"{planned.rounds} extension round(s)\n")
        print(format_plan(planned))
    if effects:
        print(f"\nFactor effects on {args.beta_metric} "
              f"(paired by replication ID, {args.confidence:.0%} CI)\n")
        print(format_effects(effects, args.beta_metric))
    print(f"\nWrote {', '.join(written)} to {out}")
    return results


if __name__ == "__main__":
    main()
