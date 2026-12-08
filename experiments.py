"""2x2x2 fleet/policy/demand experiment built on replications.run_replications.

Run ``python experiments.py --replications 10 --seed 12345``. Results are
written to ``results/experiment_replications.csv`` (every replication with its
scenario columns) and ``results/experiment_summary.csv`` (mean, sample standard
deviation and n per scenario). Confidence intervals and replication planning
are left to the inference module.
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


def format_summary(results: Iterable[ScenarioResult]) -> str:
    header = (f"{'scenario':<26}{'n':>4}{'queue delay':>16}{'time in sys':>16}"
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
            + cell(row, "avg_time_in_system")
            + cell(row, "time_avg_queue_length", width=14)
            + cell(row, "time_avg_number_in_system")
            + cell(row, "driver_utilization", 100)
            + cell(row, "abandonment_rate", 100, width=15)
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> list[ScenarioResult]:
    parser = argparse.ArgumentParser(description="Run the 2x2x2 dispatch experiment.")
    parser.add_argument("--replications", type=int, default=10)
    parser.add_argument("--seed", type=int, default=12345, help="master seed (>= 0)")
    parser.add_argument("--start-id", type=int, default=0)
    parser.add_argument("--duration", type=float, default=EXPERIMENT_DURATION_MINUTES)
    parser.add_argument("--warmup", type=float, default=EXPERIMENT_WARMUP_MINUTES)
    parser.add_argument("--pickup-mode", choices=("distance_aware", "uniform"),
                        default=EXPERIMENT_PICKUP_MODE)
    parser.add_argument("--output-dir", type=Path, default=Path("results"))
    args = parser.parse_args(argv)

    try:
        base = experiment_base_config(duration_minutes=args.duration,
                                      warmup_minutes=args.warmup,
                                      pickup_mode=args.pickup_mode)
        results = run_experiment(args.replications, args.seed, base, args.start_id)
    except ValueError as error:
        parser.error(str(error))

    args.output_dir.mkdir(parents=True, exist_ok=True)
    replications_path = args.output_dir / "experiment_replications.csv"
    summary_path = args.output_dir / "experiment_summary.csv"
    export_experiment_replications(results, replications_path)
    export_experiment_summary(results, summary_path)

    print(f"{len(results)} scenarios x {args.replications} replications, "
          f"master seed {args.seed}, horizon {base.duration_minutes:g} min, "
          f"warm-up {base.warmup_minutes:g} min, {base.pickup_mode} pickup")
    print("Values are mean (sample std) across replications.\n")
    print(format_summary(results))
    print(f"\nWrote {replications_path} and {summary_path}")
    return results


if __name__ == "__main__":
    main()
