"""Independent, reproducible replications using the existing engine and metrics.

The engine seeds eight streams from ``abs(random_seed) + 0..7``. Replication
``i`` uses base seed ``master_seed + 8 * i``, so bundles of different IDs under
one master seed never overlap. Master seeds must be nonnegative, since a
negative seed would alias its positive counterpart through ``abs()``. Continue
a batch with the same master seed and a ``start_id`` past the IDs already used.
Different master seeds alone do not guarantee disjoint bundles.
"""

from collections import Counter
from collections.abc import Iterable
import csv
from dataclasses import asdict, dataclass, fields, replace
import json
from os import PathLike

from config import SimulationConfig
from metrics import (
    abandonment_rate,
    average_queue_delay,
    average_rider_waiting_time,
    average_time_in_system,
    average_waiting_time,
    driver_utilization,
    time_average_number_in_system,
    time_average_queue_length,
)
from simulation import RideSharingSimulation


STREAM_NAMES = (
    "arrivals", "patience", "pickup_duration", "trip_duration",
    "driver_location", "pickup_location", "destination", "dispatch",
)
STREAMS_PER_REPLICATION = len(STREAM_NAMES)


def _require_int(value: object, name: str, minimum: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        bound = "positive" if minimum == 1 else "nonnegative"
        raise ValueError(f"{name} must be a {bound} integer.")


def replication_base_seed(master_seed: int, replication_id: int) -> int:
    """Return ``master_seed + 8 * replication_id`` after validating both inputs."""
    _require_int(master_seed, "master_seed", 0)
    _require_int(replication_id, "replication_id", 0)
    return master_seed + STREAMS_PER_REPLICATION * replication_id


def replication_stream_seeds(master_seed: int, replication_id: int) -> tuple[int, ...]:
    """The eight engine stream seeds, in ``STREAM_NAMES`` order."""
    base_seed = replication_base_seed(master_seed, replication_id)
    return tuple(base_seed + offset for offset in range(STREAMS_PER_REPLICATION))


@dataclass(frozen=True)
class ReplicationResult:
    """One independent run's settings, end-of-run counts and unrounded metrics.

    ``config`` is the actual configuration as a dict, including the replication's
    ``random_seed``. Counts describe the whole run ledger at the horizon.
    Metrics cover the observation window ``[warmup, horizon]``: customer metrics
    use customers arriving at or after ``warmup``, and each ``*_count`` field is
    the size of the population behind the neighbouring value. A metric with an
    empty population is ``None``, never an observed zero.
    """

    replication_id: int
    base_seed: int
    stream_seeds: tuple[int, ...]
    config: dict[str, object]
    horizon: float
    warmup: float
    arrivals: int
    completed: int
    abandoned: int
    in_service_at_end: int
    waiting_at_end: int
    avg_queue_delay: float | None
    avg_queue_delay_count: int
    avg_time_in_system: float | None
    avg_time_in_system_count: int
    time_avg_queue_length: float
    time_avg_number_in_system: float
    driver_utilization: float
    abandonment_rate: float | None
    abandonment_rate_count: int
    # Project 9 waiting times (metrics.average_waiting_time /
    # average_rider_waiting_time). Defaults keep older constructors valid.
    avg_waiting_time: float | None = None
    avg_waiting_time_count: int = 0
    avg_rider_waiting_time: float | None = None
    avg_rider_waiting_time_count: int = 0


METRIC_NAMES = (
    "avg_queue_delay", "avg_time_in_system", "time_avg_queue_length",
    "time_avg_number_in_system", "driver_utilization", "abandonment_rate",
    "avg_waiting_time", "avg_rider_waiting_time",
)


def _run_one(config: SimulationConfig, master_seed: int, replication_id: int) -> ReplicationResult:
    base_seed = replication_base_seed(master_seed, replication_id)
    run_config = replace(config, random_seed=base_seed)
    sim = RideSharingSimulation(run_config)
    sim.run()

    horizon = sim.env.now
    warmup = float(run_config.warmup_minutes)
    requests = sim.requests
    history = sim.event_history
    statuses = Counter(request.status for request in requests)
    observed = [request for request in requests if request.arrival_time >= warmup]
    queue_delay = average_queue_delay(requests, warmup)
    waiting_time = average_waiting_time(requests, warmup)
    rider_wait = average_rider_waiting_time(requests, warmup)
    system_time = average_time_in_system(requests, warmup)
    return ReplicationResult(
        replication_id=replication_id,
        base_seed=base_seed,
        stream_seeds=replication_stream_seeds(master_seed, replication_id),
        config=asdict(run_config),
        horizon=horizon,
        warmup=warmup,
        arrivals=len(requests),
        completed=statuses["completed"],
        abandoned=statuses["abandoned"],
        in_service_at_end=statuses["in_service"],
        waiting_at_end=statuses["waiting"],
        avg_queue_delay=queue_delay.mean if queue_delay.count else None,
        avg_queue_delay_count=queue_delay.count,
        avg_time_in_system=system_time.mean if system_time.count else None,
        avg_time_in_system_count=system_time.count,
        time_avg_queue_length=time_average_queue_length(history, horizon, warmup),
        time_avg_number_in_system=time_average_number_in_system(history, horizon, warmup),
        driver_utilization=driver_utilization(
            history, horizon, run_config.fleet_size, warmup
        ),
        abandonment_rate=abandonment_rate(observed) if observed else None,
        abandonment_rate_count=len(observed),
        avg_waiting_time=waiting_time.mean if waiting_time.count else None,
        avg_waiting_time_count=waiting_time.count,
        avg_rider_waiting_time=rider_wait.mean if rider_wait.count else None,
        avg_rider_waiting_time_count=rider_wait.count,
    )


def run_replications(
    config: SimulationConfig,
    n_replications: int,
    master_seed: int = 12345,
    start_id: int = 0,
) -> list[ReplicationResult]:
    """Run IDs ``start_id .. start_id + n_replications - 1``, one fresh engine each.

    Every replication uses ``dataclasses.replace(config, random_seed=base_seed)``;
    the supplied ``config.random_seed`` is ignored and ``config.warmup_minutes``
    sets the metric window. Equal arguments reproduce identical results.
    Failed runs propagate their exception.
    """
    if not isinstance(config, SimulationConfig):
        raise TypeError("config must be a SimulationConfig.")
    _require_int(n_replications, "n_replications", 1)
    _require_int(master_seed, "master_seed", 0)
    _require_int(start_id, "start_id", 0)
    return [_run_one(config, master_seed, replication_id)
            for replication_id in range(start_id, start_id + n_replications)]


_SCALAR_FIELDS = tuple(f.name for f in fields(ReplicationResult)
                       if f.name not in ("stream_seeds", "config"))
CONFIG_COLUMNS = tuple(f"config_{f.name}" for f in fields(SimulationConfig))
STREAM_SEED_COLUMNS = tuple(f"stream_seed_{name}" for name in STREAM_NAMES)
CSV_COLUMNS = (
    *_SCALAR_FIELDS[:2], *STREAM_SEED_COLUMNS, *_SCALAR_FIELDS[2:], *CONFIG_COLUMNS,
)


def replication_csv_row(result: ReplicationResult) -> dict[str, object]:
    """Flatten one result into ``CSV_COLUMNS`` keys, without rounding."""
    row = {name: getattr(result, name) for name in _SCALAR_FIELDS}
    row.update(zip(STREAM_SEED_COLUMNS, result.stream_seeds))
    row.update((f"config_{key}", value) for key, value in result.config.items())
    return {column: row[column] for column in CSV_COLUMNS}


def export_replications_csv(
    results: Iterable[ReplicationResult], output_path: str | PathLike[str]
) -> None:
    """Write UTF-8 CSV, one row per result in input order.

    None becomes an empty cell; empty input writes only the header. The parent
    directory must exist; existing files are overwritten and I/O errors propagate.
    """
    with open(output_path, "w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(replication_csv_row(result) for result in results)


def export_replications_json(
    results: Iterable[ReplicationResult], output_path: str | PathLike[str]
) -> None:
    """Write a UTF-8 JSON list of result objects in input order.

    None becomes null and tuples become lists; non-finite numbers are rejected.
    """
    rows = [asdict(result) for result in results]
    with open(output_path, "w", encoding="utf-8") as output:
        json.dump(rows, output, indent=2, allow_nan=False)
        output.write("\n")
