"""Finite-run statistics in minutes, without rounding or modifying records.

Use records from a successful run. Empty means return 0.0/count 0, not a sample.
Every metric accepts an optional warm-up ``start_time`` (default 0.0, giving the
full-run results): customer metrics keep only arrivals at or after it, and time
averages integrate over [start_time, T] and divide by T - start_time.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from math import fsum, isfinite
from typing import Literal

from simulation import RideRequest, SimulationEvent


@dataclass(frozen=True)
class SampleMean:
    """Sample mean in minutes and its observation count."""

    mean: float
    count: int


def _sample_mean(values: Iterable[float]) -> SampleMean:
    samples = tuple(values)
    return SampleMean(fsum(samples) / len(samples) if samples else 0.0, len(samples))


def _validate_start_time(start_time: float) -> None:
    if (
        isinstance(start_time, bool)
        or not isinstance(start_time, (int, float))
        or not isfinite(start_time)
        or start_time < 0
    ):
        raise ValueError("Warm-up start time must be finite and nonnegative.")


def _observed(requests: Iterable[RideRequest], start_time: float) -> list[RideRequest]:
    _validate_start_time(start_time)
    return [r for r in requests if r.arrival_time >= start_time]


def average_queue_delay(
    requests: Iterable[RideRequest], start_time: float = 0.0
) -> SampleMean:
    """Mean assignment minus arrival, including unfinished service.

    Excludes abandoned and still-waiting customers, and excludes pickup travel.
    A zero assignment timestamp is valid.
    """
    return _sample_mean(
        r.driver_assignment_time - r.arrival_time
        for r in _observed(requests, start_time)
        if r.status != "abandoned" and r.driver_assignment_time is not None
    )


def average_waiting_time(
    requests: Iterable[RideRequest], start_time: float = 0.0
) -> SampleMean:
    """Mean delay in the waiting queue: arrival to assignment *or* abandonment.

    Every customer who has left the queue counts, so abandoned customers
    contribute their full patience. This is the queue delay that satisfies
    Little's law with ``time_average_queue_length``. Customers still waiting at
    the horizon are censored and excluded.
    """
    return _sample_mean(
        (r.abandonment_time if r.status == "abandoned" else r.driver_assignment_time)
        - r.arrival_time
        for r in _observed(requests, start_time)
        if r.status == "abandoned" or r.driver_assignment_time is not None
    )


def average_rider_waiting_time(
    requests: Iterable[RideRequest], start_time: float = 0.0
) -> SampleMean:
    """Project 9 rider waiting time: arrival to pickup *or* abandonment.

    Includes the driver's pickup travel for served customers and the time to
    cancel for abandoned ones. Customers still waiting, or assigned but not yet
    picked up at the horizon, are censored and excluded.
    """
    return _sample_mean(
        (r.abandonment_time if r.status == "abandoned" else r.pickup_completion_time)
        - r.arrival_time
        for r in _observed(requests, start_time)
        if r.status == "abandoned" or r.pickup_completion_time is not None
    )


def average_time_in_system(
    requests: Iterable[RideRequest], start_time: float = 0.0
) -> SampleMean:
    """Mean completion minus arrival over completed trips only.

    Abandoned and unfinished customers are excluded from sum and denominator.
    """
    return _sample_mean(
        r.completion_time - r.arrival_time
        for r in _observed(requests, start_time)
        if r.status == "completed" and r.completion_time is not None
    )


def _time_average(
    history: Iterable[SimulationEvent],
    horizon: float,
    field: Literal["waiting", "in_system", "busy_drivers"],
    capacity: int | None = None,
    start_time: float = 0.0,
) -> float:
    """Integrate post-event states over [start_time, horizon], optionally per capacity.

    Sort by (time, sequence), starting from zero and holding the last state to T.
    Equal-time rows have zero area; rows beyond T do not contribute, and time
    before start_time is skipped. An empty window (including T=0) returns 0.0
    without validating history. Reject negative/nonfinite inputs, a start after
    the horizon, and states above the supplied capacity.
    """
    if not isfinite(horizon) or horizon < 0:
        raise ValueError("Observation horizon must be finite and nonnegative.")
    _validate_start_time(start_time)
    if start_time > horizon:
        raise ValueError("Warm-up start time must not exceed the horizon.")
    window = horizon - start_time
    if window == 0:
        return 0.0
    rows = list(history)
    if any(not isfinite(event.time) or event.time < 0 for event in rows):
        raise ValueError("Event timestamps must be finite and nonnegative.")
    rows.sort(key=lambda event: (event.time, event.sequence))
    previous_time = 0.0
    previous_state = 0.0
    contributions = []
    for event in rows:
        if event.time > horizon:
            break
        if event.time > start_time:
            elapsed = event.time - max(previous_time, start_time)
            contributions.append(previous_state * (elapsed / window))
        value = getattr(event, field)
        if not isfinite(value) or value < 0 or (capacity is not None and value > capacity):
            raise ValueError(f"Invalid {field} state for observation window.")
        previous_state = value if capacity is None else value / capacity
        previous_time = event.time
    elapsed = horizon - max(previous_time, start_time)
    contributions.append(previous_state * (elapsed / window))
    return fsum(contributions)


def time_average_queue_length(
    history: Iterable[SimulationEvent], horizon: float, start_time: float = 0.0
) -> float:
    """Integral of Q(t) / T, including unfinished waiting through the horizon."""
    return _time_average(history, horizon, "waiting", start_time=start_time)


def time_average_number_in_system(
    history: Iterable[SimulationEvent], horizon: float, start_time: float = 0.0
) -> float:
    """Integral of engine N(t) / T: waiting plus pickup/trip, until departure."""
    return _time_average(history, horizon, "in_system", start_time=start_time)


def driver_utilization(
    history: Iterable[SimulationEvent],
    horizon: float,
    fleet_size: int,
    start_time: float = 0.0,
) -> float:
    """Integral of B(t) / (fleet_size * T), as a fraction in [0, 1].

    Includes pickup, trip, and partial service at T. Use the configured fleet.
    Reject invalid capacity or B; clamp only floating-point drift above one.
    """
    if isinstance(fleet_size, bool) or not isinstance(fleet_size, int) or fleet_size <= 0:
        raise ValueError("Fleet size must be a positive integer.")
    return min(1.0, _time_average(history, horizon, "busy_drivers", fleet_size, start_time))


def abandonment_rate(requests: Iterable[RideRequest], start_time: float = 0.0) -> float:
    """Abandoned / all arrivals, including unfinished arrivals; fraction [0, 1]."""
    rows = _observed(requests, start_time)
    return sum(r.status == "abandoned" for r in rows) / len(rows) if rows else 0.0


def calculate_simulation_metrics(requests: list[RideRequest]) -> dict[str, float]:
    """Legacy two-key API, also re-exported by main.

    Its rate is a percentage; individual metric functions expose counts and
    fraction-valued rates.
    """
    return {
        "average_waiting_time": average_queue_delay(requests).mean,
        "abandonment_rate_percent": abandonment_rate(requests) * 100,
    }
