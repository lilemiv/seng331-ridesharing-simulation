"""Matplotlib figures for the replicated experiment: intervals, effects, interactions.

Static figures for the notebook and report. Colours follow a fixed categorical
order (blue, orange, aqua); text stays in neutral inks and every figure has a
single y-axis.
"""

from collections.abc import Iterable, Sequence
from math import sqrt
from pathlib import Path

import matplotlib.pyplot as plt

from factor_analysis import FactorEffect
from inference import compute_confidence_interval, extract_metric_values, student_t_ppf

SERIES = ("#257de0", "#f47230", "#00b894")  # Categorical slots 1-3, fixed order.
TEXT = "#191919"
TEXT_SECONDARY = "#666666"
GRID = "#e6e6e6"
REFERENCE = "#9c9c9c"

METRIC_LABELS = {
    "avg_queue_delay": "Queue delay, assigned only (min)",
    "avg_waiting_time": "Delay in queue incl. abandoners (min)",
    "avg_rider_waiting_time": "Rider wait to pickup/abandonment (min)",
    "avg_time_in_system": "Time in system, completed (min)",
    "time_avg_queue_length": "Time-average queue length",
    "time_avg_number_in_system": "Time-average number in system",
    "driver_utilization": "Driver utilization",
    "abandonment_rate": "Abandonment rate",
}


def _style(ax, grid_axis: str = "y") -> None:
    ax.grid(True, axis=grid_axis, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(REFERENCE)
    ax.tick_params(colors=TEXT_SECONDARY, labelcolor=TEXT)


def _values(result, metric: str) -> list[float]:
    return extract_metric_values(result.replications, metric)[0]


def _ci(values, metric: str, confidence: float):
    return compute_confidence_interval(values, metric, confidence)


def _t(confidence: float, df: int) -> float:
    return student_t_ppf(0.5 + confidence / 2.0, df)


def plot_scenario_intervals(
    stages: Sequence[tuple[str, Iterable]], metric: str, confidence: float = 0.95,
    beta: float | None = None,
):
    """Mean and CI per scenario; one series per stage, e.g. pilot vs. final."""
    stages = [(name, list(results)) for name, results in stages]
    names = [result.scenario.name for result in stages[0][1]]
    fig, ax = plt.subplots(figsize=(9, 0.55 * len(names) + 1.6))
    offset = 0.18 if len(stages) > 1 else 0.0
    for index, (stage, results) in enumerate(stages):
        for row, result in enumerate(results):
            ci = _ci(_values(result, metric), metric, confidence)
            y = row + (index - (len(stages) - 1) / 2) * 2 * offset
            ax.errorbar(ci.mean, y, xerr=ci.half_width, fmt="o", markersize=6,
                        color=SERIES[index], ecolor=SERIES[index], elinewidth=2,
                        capsize=0, label=f"{stage} (n={ci.n_valid})" if row == 0 else None)
    ax.set_yticks(range(len(names)), names)
    ax.invert_yaxis()
    ax.set_xlabel(f"{METRIC_LABELS.get(metric, metric)}, mean and {confidence:.0%} CI",
                  color=TEXT)
    title = f"{METRIC_LABELS.get(metric, metric)} by scenario"
    if beta is not None:
        title += f"  (target half-width beta = {beta:g})"
    ax.set_title(title, color=TEXT, loc="left")
    _style(ax, "x")
    if len(stages) > 1:
        ax.legend(frameon=False, loc="lower right")
    fig.tight_layout()
    return fig


def plot_factor_effects(effects: Iterable[FactorEffect], metric: str):
    """Effect estimates with CIs; filled markers when the CI excludes zero."""
    rows = [effect for effect in effects if effect.metric == metric]
    fig, ax = plt.subplots(figsize=(9, 0.5 * len(rows) + 1.6))
    ax.axvline(0.0, color=REFERENCE, linewidth=1)
    for y, effect in enumerate(rows):
        half = 0.0 if effect.interval is None else effect.interval.half_width
        filled = bool(effect.significant)
        ax.errorbar(effect.estimate, y, xerr=half, fmt="o", markersize=7,
                    color=SERIES[0], ecolor=SERIES[0], elinewidth=2, capsize=0,
                    markerfacecolor=SERIES[0] if filled else "white")
        ax.annotate(f"{effect.estimate:+.3f}" + ("" if filled else "  (CI includes 0)"),
                    (effect.estimate + half, y), xytext=(6, 0), textcoords="offset points",
                    va="center", fontsize=9, color=TEXT_SECONDARY)
    ax.set_yticks(range(len(rows)), [effect.label for effect in rows])
    ax.invert_yaxis()
    ax.set_xlabel(f"Effect, high - low level: {METRIC_LABELS.get(metric, metric)}",
                  color=TEXT)
    level = next((e.interval.confidence_level for e in rows if e.interval is not None), None)
    ax.set_title("Main and interaction effects (paired by replication"
                 + ("" if level is None else f", {level:.0%} CI") + ")",
                 color=TEXT, loc="left")
    _style(ax, "x")
    ax.margins(x=0.25)
    fig.tight_layout()
    return fig


def plot_interactions(results: Iterable, metric: str, confidence: float = 0.95):
    """Small multiples by dispatch policy: metric vs. demand, one line per fleet."""
    results = list(results)
    policies = sorted({r.scenario.dispatch_policy for r in results})
    fleets = sorted({r.scenario.fleet_size for r in results})
    fig, axes = plt.subplots(1, len(policies), figsize=(10, 4), sharey=True)
    for ax, policy in zip(axes, policies):
        for index, fleet in enumerate(fleets):
            rows = sorted((r for r in results if r.scenario.dispatch_policy == policy
                           and r.scenario.fleet_size == fleet),
                          key=lambda r: r.scenario.demand_scale)
            xs = [r.scenario.demand_scale for r in rows]
            cis = [_ci(_values(r, metric), metric, confidence) for r in rows]
            ax.errorbar(xs, [ci.mean for ci in cis], yerr=[ci.half_width for ci in cis],
                        color=SERIES[index], linewidth=2, marker="o", markersize=6,
                        capsize=0, label=f"{fleet} drivers")
            ax.annotate(f"{fleet} drivers", (xs[-1], cis[-1].mean), xytext=(8, 0),
                        textcoords="offset points", va="center", fontsize=9, color=TEXT)
        ax.set_title(f"{policy} dispatch", color=TEXT, loc="left")
        ax.set_xticks(xs, [f"x{x:g}" for x in xs])
        ax.set_xlabel("Demand scale", color=TEXT)
        ax.margins(x=0.3)
        _style(ax)
    axes[0].set_ylabel(METRIC_LABELS.get(metric, metric), color=TEXT)
    axes[-1].legend(frameon=False, loc="upper left")
    fig.suptitle(f"Fleet x demand interaction, mean and {confidence:.0%} CI",
                 color=TEXT, x=0.01, ha="left")
    fig.tight_layout()
    return fig


def plot_half_width_convergence(result, metric: str, beta: float, confidence: float = 0.95):
    """CI half-width as replications accumulate, against the beta target."""
    values = _values(result, metric)
    ns = list(range(2, len(values) + 1))
    widths = [_ci(values[:n], metric, confidence).half_width for n in ns]
    pilot_std = _ci(values[:min(10, len(values))], metric, confidence).std_dev
    predicted = [_t(confidence, n - 1) * pilot_std / sqrt(n) for n in ns]
    fig, ax = plt.subplots(figsize=(9, 4))
    ax.plot(ns, widths, color=SERIES[0], linewidth=2, label="observed half-width")
    ax.plot(ns, predicted, color=SERIES[1], linewidth=2, linestyle="--",
            label="predicted from pilot (n=10) std")
    ax.axhline(beta, color=REFERENCE, linewidth=1)
    ax.annotate(f"beta = {beta:g}", (ns[-1], beta), xytext=(0, 4), textcoords="offset points",
                ha="right", va="bottom", fontsize=9, color=TEXT_SECONDARY)
    ax.set_xlabel("Number of replications", color=TEXT)
    ax.set_ylabel(f"{confidence:.0%} CI half-width", color=TEXT)
    ax.set_title(f"{result.scenario.name}: {METRIC_LABELS.get(metric, metric)}",
                 color=TEXT, loc="left")
    ax.legend(frameon=False)
    _style(ax)
    fig.tight_layout()
    return fig


def save_experiment_figures(results, effects, directory, metric: str,
                            confidence: float = 0.95) -> list[str]:
    """Save the interval, effect and interaction figures as PNG; return paths."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    figures = {
        f"intervals_{metric}.png": plot_scenario_intervals([("final", results)], metric,
                                                           confidence),
        f"interactions_{metric}.png": plot_interactions(results, metric, confidence),
    }
    if effects:
        figures[f"effects_{metric}.png"] = plot_factor_effects(effects, metric)
    written = []
    for name, fig in figures.items():
        path = directory / name
        fig.savefig(path, dpi=150)
        plt.close(fig)
        written.append(str(Path("figures") / name))
    return written
