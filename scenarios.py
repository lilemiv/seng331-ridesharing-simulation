"""Reusable illustrative configurations, independent of experiment runners."""

from dataclasses import replace

from config import SimulationConfig


_SCENARIO_CHANGES = {
    "baseline": {},
    "low_demand": {"mean_interarrival_minutes": 1.5},
    "high_demand": {"mean_interarrival_minutes": 0.25},
    "small_fleet": {"fleet_size": 5},
    "large_fleet": {"fleet_size": 40},
}
SCENARIO_NAMES = tuple(_SCENARIO_CHANGES)

EXPERIMENT_DURATION_MINUTES = 480.0
EXPERIMENT_WARMUP_MINUTES = 60.0


def get_scenario(name: str = "baseline", **overrides) -> SimulationConfig:
    """Return a validated preset with explicit overrides taking precedence.

    Unspecified fields retain SimulationConfig defaults, including seed/horizon.
    """
    try:
        changes = _SCENARIO_CHANGES[name]
    except KeyError as error:
        raise ValueError(
            f"Unknown scenario {name!r}; choose from {', '.join(SCENARIO_NAMES)}."
        ) from error
    return replace(SimulationConfig(), **{**changes, **overrides})


def get_experiment_config(**overrides) -> SimulationConfig:
    """Baseline settings with the recommended 480-minute horizon and 60-minute warm-up.

    The named presets above keep their 60-minute, no-warm-up defaults.
    """
    return replace(SimulationConfig(), **{
        "duration_minutes": EXPERIMENT_DURATION_MINUTES,
        "warmup_minutes": EXPERIMENT_WARMUP_MINUTES,
        **overrides,
    })
