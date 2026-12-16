# Project 9: Ride-Sharing Dispatch in a City Zone

A university Modeling and Simulation with Python project. This repository contains
the core discrete-event simulation engine, performance statistics, and a schematic
Tkinter 2D event-history viewer. All simulation times are minutes. Weeks 1-2 and
Person 1's Week 3 dispatch are complete, including CI, reusable configurations,
optional raw event export, bounded reliability tests, finite-run performance
metrics and the initial visualization prototype. Week 4 adds independent
replications (`replications.py`), an optional warm-up window and a 2x2x2
fleet/policy/demand experiment runner (`experiments.py`).

Requests arrive through a Poisson process. A SimPy Resource gates FIFO capacity,
subject to exponential patience before assignment. Named drivers are selected
by random or nearest dispatch and move to the customer's destination on completion.
Assigned drivers remain occupied through pickup and lognormal trip stages.

Main was synchronized to `f46ece5bd797a540a2ce1be4cace1ddb1244b85a` after merged
[PR #12](https://github.com/lilemiv/seng331-ridesharing-simulation/pull/12)
reverted merged [PR #11](https://github.com/lilemiv/seng331-ridesharing-simulation/pull/11)
for team workflow reasons. The combined work remains recoverable at `c5bc097`
and its original branch. PR #7 dispatch, PR #10 optional pickup and the earlier
initial viewer, plots and notebook are preserved.

An optional `pickup_mode="distance_aware"` uses pickup overhead plus assignment
distance / speed. The default remains `"uniform"`; see
[Distance-aware pickup](docs/DISTANCE_AWARE_PICKUP.md) for parameters, assumptions,
and reproducible examples for both dispatch policies.

## Event Graph

The code-aligned Event Graph and detailed lifecycle explanations are available in [EVENT_GRAPH.md](EVENT_GRAPH.md).

```mermaid
flowchart TD
    arrival([Request Arrival])
    available{"Driver Availability<br/>Check"}
    queue["Waiting Queue - FIFO<br/>Patience: Exponential, mean 5 min"]
    abandon([Customer Abandonment])
    assign([Driver Assignment])
    pickup["Pickup<br/>Uniform 2–8 min (default) or base delay + distance/speed (distance_aware);<br/>driver busy"]
    pickupDone([Pickup Completion])
    trip["Trip execution<br/>Lognormal, arithmetic mean 10 min; driver busy"]
    tripDone([Trip Completion])
    release([Driver Release])

    arrival -->|"Next arrival after<br/>Exponential interarrival, mean 0.75 min"| arrival
    arrival --> available
    available -->|"Free capacity, FIFO turn,<br/>and before patience deadline"| assign
    available -->|"Otherwise: wait or expire"| queue
    queue -->|"Free capacity, FIFO turn,<br/>and strictly before patience deadline"| assign
    queue -->|"Patience deadline reached<br/>Expiry wins exact ties"| abandon
    assign --> pickup
    pickup --> pickupDone
    pickupDone --> trip
    trip --> tripDone
    tripDone --> release
    release -.->|"Capacity signal:<br/>check the next eligible FIFO waiter"| available
```

Arrivals continue independently of customers already waiting or in service. Each
customer samples patience on arrival and either receives a free driver immediately
when eligible or waits in FIFO order. Abandonment applies only before assignment; reaching the
patience deadline wins an exact tie with driver availability. Assigned drivers
remain occupied through pickup and trip, then become available at trip completion.
The dashed link signals released capacity for the next FIFO waiter; a completed
customer leaves the system and never returns to the queue or abandons. The times
shown are configurable defaults, measured in minutes.

## Install and run (PowerShell)

Use Python 3.10 or newer. The checked environment is Python 3.14.7 and SimPy 4.1.2.
Run these commands from the project directory; activating the environment is optional.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
.\.venv\Scripts\python.exe -B -m unittest discover -v
```

On macOS/Linux, use `.venv/bin/python` in place of the Windows executable path.
Dependencies in `requirements.txt` are SimPy (`simpy>=4.1,<5`) and Matplotlib. Tests
use `unittest`; full discovery also imports Tkinter for the replay-state tests,
but does not open a GUI. See the visualization section for Tcl/Tk requirements.

## Continuous integration

`.github/workflows/python-tests.yml` runs unittest discovery on Python 3.14 for
Pull Requests targeting `main` and pushes to `main`. It installs `requirements.txt`
on a fresh Ubuntu runner. Test failures fail the job; no external keys or secrets
are required, and the workflow has only `contents: read` permission.

Open a Pull Request's **Checks** tab to see **Python tests / unittest**, or open
the repository's **Actions** tab and select **Python tests**. Expand the install
and test steps to inspect logs. A local passing run does not establish that a
GitHub-hosted run has passed. Run the same tests locally with:

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -v
```

See the official [workflow syntax](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax)
and [Python setup action](https://github.com/actions/setup-python/tree/v6) for the
workflow format and runner setup. Repository owners must enable Actions if it has
been disabled; this change does not alter repository settings or branch protection.

## Use the engine

```python
from config import SimulationConfig
from simulation import RideSharingSimulation

simulation = RideSharingSimulation(SimulationConfig(fleet_size=20, random_seed=42))
simulation.run()  # Runs once to the exclusive configured horizon and validates results.
requests = simulation.requests
history = simulation.event_history
waiting_customers = simulation.waiting_requests
busy_drivers = simulation.busy_driver_count
```

Configuration is a frozen dataclass. Create a new configuration and simulation to
change settings or repeat a run. Each simulation owns its RNG streams; global
Python random state is unchanged. Full parameter and result definitions are in
[TEAM_HANDOFF.md](TEAM_HANDOFF.md).

## Reusable configurations

Reusable configurations are available through `scenarios.get_scenario(name,
**overrides)`. They return fresh, validated `SimulationConfig` objects without
running simulations. Explicit overrides take precedence; all other settings
(including seed 42, the 60-minute horizon and zero warm-up) retain the existing
defaults. `get_experiment_config(**overrides)` separately returns the recommended
experiment setting: `duration_minutes=480` and `warmup_minutes=60`
(`EXPERIMENT_DURATION_MINUTES`, `EXPERIMENT_WARMUP_MINUTES`).

| Preset | Difference from baseline |
| --- | --- |
| `baseline` | No changes: interarrival mean 0.75 minutes, fleet 20 |
| `low_demand` | Interarrival mean 1.5 minutes |
| `high_demand` | Interarrival mean 0.25 minutes |
| `small_fleet` | Fleet size 5 |
| `large_fleet` | Fleet size 40 |

These are illustrative configurations, not experimental results or calibrated
recommendations. Demand and fleet changes are separate; combine them explicitly
when needed. `main.py` continues to use the unchanged default configuration.

```python
from scenarios import get_scenario
from simulation import RideSharingSimulation

simulation = RideSharingSimulation(get_scenario("high_demand", random_seed=42))
simulation.run()
```

## Optional CSV export

```python
from event_export import export_event_history

export_event_history(simulation.event_history, "events.csv")
```

Normal runs create no CSV. The explicit exporter writes UTF-8 with a header and
all actual `SimulationEvent` fields: `sequence`, `time`, `event_type`, `request_id`,
`request_status`, `service_stage`, `arrivals`, `waiting` (Q), `in_system` (N),
`busy_drivers` (B), `completed`, and `abandoned`. Time is in minutes; missing
values are empty cells. Rows retain input order, including equal timestamps;
values are not rounded. Empty histories produce a header only. Choose any output
path whose parent already exists; an existing file is overwritten. Reopen using
`csv.DictReader`. Full field definitions are in [TEAM_HANDOFF.md](TEAM_HANDOFF.md).

## Tkinter 2D city visualization

From the repository directory, run either command with the configured Python:

```powershell
python city_visualization.py
python city_visualization.py --csv events.csv
```

For the project virtual environment, replace `python` with
`.\.venv\Scripts\python.exe` (Windows) or `.venv/bin/python` (macOS/Linux).
The first command runs `RideSharingSimulation(SimulationConfig())` once and then
replays its `event_history`. The second loads an existing CSV created by
`export_event_history`, as shown above, without running a new simulation.
`main.py` runs the console simulation and statistics; it does not launch the viewer.

`CityViewer` displays customers in waiting, pickup, trip, completed, and abandoned
areas, with event details, simulation time, and aggregate counts. Play/Pause,
Restart, and a speed slider control replay. `normalize_events()` accepts engine
events or CSV dictionaries and returns ordered `ReplayEvent` records;
`ReplayState.apply()` reconstructs customer stages from lifecycle transitions
and checks them against the recorded counts. Same-time events retain sequence
order and are drawn together. Full replay requires start/end boundary events;
a header-only CSV cannot be replayed. See [TEAM_HANDOFF.md](TEAM_HANDOFF.md#7-instructions-for-the-animation-and-notebook-developer)
for interfaces and a direct Python example.

The viewer requires Python's `tkinter`/`ttk` modules, the Tcl/Tk runtime, and an
accessible graphical desktop. If Tkinter is absent, install your Python
distribution's Tcl/Tk support; it is not provided by `requirements.txt` or a pip
package. A headless runner can execute replay-state tests if Tkinter is importable,
but cannot open `tk.Tk()` without a display. The console engine and CSV export
can run without opening a window.

Importing Tkinter alone does not verify its runtime installation: `tk.Tk()` can
still fail if Tcl/Tk files such as `init.tcl` are missing. Restore the Python
distribution's Tcl/Tk support before launching the viewer in that case.

This is a **schematic 2D prototype**, not a complete geographic driver movement
simulation or the final polished bonus animation. Roads, buildings, and customer
positions are illustrative. Customers change areas at recorded events; there are
no geographic routes or continuous driver movement in the viewer. The engine
does expose driver IDs, coordinates and both dispatch policies. Crowded areas
show overflow counts. Initial Q(t)/B(t) plots are in `simulation_plots.py`, and
the Version 1 analysis notebook is `ridesharing_analysis.ipynb` (both merged in
PR #8). Notebook enhancements and broader GUI verification remain pending.

## Performance statistics (`metrics.py`)

`metrics.py` reads the existing request ledger and event history after a successful
`run()`. Calculations retain full precision; only console output is formatted.
All customer times and integration timestamps are minutes.

| Function | Definition and denominator |
| --- | --- |
| `average_queue_delay(requests)` | Mean assignment minus arrival over assigned customers, including unfinished pickup/trip; excludes abandoned and still waiting |
| `average_waiting_time(requests)` | **Average delay in queue**: arrival to assignment *or abandonment*, over every customer who left the queue (abandoners included); still-waiting customers are censored. Satisfies Little's law with `time_average_queue_length` |
| `average_rider_waiting_time(requests)` | **Project 9 rider waiting time**: arrival to pickup completion *or abandonment*; customers still waiting or still in pickup are censored |
| `average_time_in_system(requests)` | Mean completion minus arrival over completed trips only; excludes abandoned and all unfinished outcomes |
| `time_average_queue_length(history, T)` | Integral of post-event `waiting` Q(t), divided by T |
| `time_average_number_in_system(history, T)` | Integral of `in_system` N(t), divided by T; N includes waiting, pickup, and trip |
| `driver_utilization(history, T, fleet_size)` | Integral of `busy_drivers` B(t), divided by fleet_size * T; pickup and trip both occupy drivers |
| `abandonment_rate(requests)` | Abandoned / all arrivals, including completed, assigned, and waiting arrivals |

The customer averages return an immutable `SampleMean` with `.mean` and `.count`;
the count is the actual denominator. No observations returns `(mean=0.0, count=0)`.
Abandoned residence time means abandonment minus arrival; it is a separate
population and is not included in either customer average. Unfinished requests
are censored, not zero-duration completions. No abandonment residence mean is
provided in this version.

Time integration sorts a copy by `(time, sequence)` and sums state times elapsed
duration. Initial Q/N/B are zero from time 0 to the first event, and the final
state persists to T. Same-time intervals have zero area; the last sequence at a
timestamp supplies the next interval's state. This is not an arithmetic mean of
event rows. Unfinished waiting and service contribute exposure until T; history
beyond T is clipped. Events exactly at T contribute no duration. Empty histories
and T=0 return 0.0. Invalid negative/nonfinite horizons or timestamps, invalid
in-window states, and invalid fleet capacity raise `ValueError`; T=0 returns
without scanning history. The engine itself still requires a positive horizon.

```python
from metrics import (
    average_queue_delay, average_time_in_system, time_average_queue_length,
    time_average_number_in_system, driver_utilization, abandonment_rate,
)

# Use the simulation created and run in "Use the engine" above.
delay = average_queue_delay(simulation.requests)
system_time = average_time_in_system(simulation.requests)
T = simulation.env.now
q_average = time_average_queue_length(simulation.event_history, T)
n_average = time_average_number_in_system(simulation.event_history, T)
utilization = driver_utilization(simulation.event_history, T, simulation.config.fleet_size)
abandonment = abandonment_rate(simulation.requests)
print(delay.mean, delay.count, system_time.mean, system_time.count)
print(f"Utilization: {utilization:.2%}; abandonment: {abandonment:.2%}")
```

Utilization and abandonment are fractions in [0, 1]; 0.65 displays as 65.00%.
The Week 1 `from main import calculate_simulation_metrics` API remains available,
with the same `average_waiting_time` and `abandonment_rate_percent` keys. Its
implementation now lives in `metrics.py`; the legacy rate key remains a percentage.
Records and RNG streams are never changed by metrics.

Default seed-42 metric output from `python main.py`:

```text
Average Queue Delay (assigned customers, n=78): 0.28 minutes
Average Time in System (completed customers, n=58): 15.01 minutes
Time-average Queue Length: 0.462
Time-average Number in System: 17.792
Driver Utilization: 86.65%
Abandonment Rate: 9.30%
```

These are descriptive results for a finite 60-minute run. No steady-state or
uncertainty claim is made. Confidence intervals and beta-based replication
sizing over independent replications are in `inference.py`.

Every metric function also accepts an optional `start_time` (default `0.0`) for a
warm-up window. Time averages integrate over `[start_time, T]` and divide by
`T - start_time`; customer means and the abandonment rate count only customers
with `arrival_time >= start_time`. With the default, all results above are
unchanged bit for bit.

## Warm-up

`SimulationConfig.warmup_minutes` (default `0.0`) must be finite, nonnegative and
shorter than `duration_minutes`. The engine still simulates from time zero and
records everything; only statistics computed by `replications.py` (and any call
passing `start_time`) discard the warm-up period. `main.py` keeps the full-run
output. The experiments use a 480-minute horizon with a 60-minute warm-up.

## Independent replications (`replications.py`)

```python
from replications import run_replications, export_replications_csv
from scenarios import get_experiment_config

results = run_replications(get_experiment_config(), 10, master_seed=12345, start_id=0)
export_replications_csv(results, "replications.csv")
```

Each replication builds a fresh `dataclasses.replace(config, random_seed=base_seed)`
and a fresh `RideSharingSimulation`. Replication `i` uses
`base_seed = master_seed + 8 * i`; since the engine seeds its eight streams from
`base_seed + 0..7`, bundles of different replication IDs never overlap. Master
seeds must be nonnegative integers (negative seeds would alias through `abs()`),
and booleans are rejected. To extend a batch, rerun with the same master seed and
`start_id` set to the next unused ID. Equal arguments reproduce identical results.

`ReplicationResult` is a frozen dataclass with `replication_id`, `base_seed`,
`stream_seeds` (8-tuple), the actual `config` as a dict, `horizon`, `warmup`,
whole-run counts (`arrivals`, `completed`, `abandoned`, `in_service_at_end`,
`waiting_at_end`) and unrounded metrics over the observation window:
`avg_queue_delay`, `avg_time_in_system`, `time_avg_queue_length`,
`time_avg_number_in_system`, `driver_utilization`, `abandonment_rate`, and the
Project 9 waiting times `avg_waiting_time` and `avg_rider_waiting_time` (last in
the dataclass, with `None`/`0` defaults so older constructors stay valid). The
customer metrics carry `*_count` fields for their populations; an empty
population gives `None`, never a fake zero. `export_replications_csv` and
`export_replications_json` write UTF-8 in input order (CSV flattens stream seeds
and config into `stream_seed_*` and `config_*` columns; `None` is an empty cell).

## Experiments (`experiments.py`)

```powershell
python experiments.py --replications 10 --seed 12345 --beta 0.1 --figures
```

The full factorial design has 2x2x2 = 8 scenarios with the Project 9 factor
levels: fleet size 20/30, dispatch policy nearest/random and demand scale 0.8/1.2.
Scaling multiplies the arrival rate, so `mean_interarrival_minutes = 0.75 / scale`
(0.9375 and 0.625). Each scenario calls `run_replications` with the same master
seed and replication IDs (common random numbers), so scenarios are positively
correlated and are compared pairwise by replication ID. The base is
`get_experiment_config()` (480 minutes, 60-minute warm-up) with
`pickup_mode="distance_aware"`: with uniform pickup the driver choice never affects
timing, so both policies would give identical results.

Steps:

1. **Pilot:** `--replications` (R0) replications of every scenario.
2. **Beta planning:** for `--beta-metric` (default `avg_waiting_time`, the average
   delay in queue including abandoners) `inference.required_replications_for_beta`
   in absolute mode gives each scenario's required replications for a confidence
   interval half-width of at most `--beta` minutes. All scenarios are extended to
   the largest requirement with new replication IDs, re-checked with the updated
   intervals and extended again if needed (capped by `--max-replications`, default
   1000). `--skip-beta` keeps only the pilot.
3. **Inference:** pilot and adjusted (final) confidence intervals for every metric
   (`inference.compute_confidence_interval`), and paired main/interaction effects
   of the three factors on every metric (`factor_analysis.py`).

Other options: `--confidence`, `--pickup-mode`, `--duration`, `--warmup`,
`--start-id`, `--output-dir`. Outputs (the directory is created if needed):

- `experiment_replications.csv`: every final replication row with `scenario`,
  `fleet_size`, `dispatch_policy` and `demand_scale` columns in front.
- `experiment_summary.csv`: mean, sample standard deviation and `n` of each metric.
- `experiment_confidence_intervals.csv`: `stage` (pilot/final), scenario, metric,
  n, mean, std, standard error, df, t critical value, bounds and half-width.
- `replication_plan.csv`: per scenario, the pilot half-width, the replications the
  pilot asked for, the final n, the adjusted interval and whether beta is met.
- `factor_effects.csv`: estimate and paired confidence interval of each main
  effect and interaction, per metric, with a `significant` flag (CI excludes 0).
- `figures/*.png` (with `--figures`): scenario intervals, effects and the fleet x
  demand interaction for the beta metric.

With `--replications 10 --seed 12345 --beta 0.1` the pilot half-width of the
20-driver, x1.2-demand scenarios was about 0.13 minutes; every scenario was
extended to 17 replications, after which all eight 95% intervals for the delay in
queue have a half-width below 0.1 minute (largest 0.078).

## Factor analysis (`factor_analysis.py`)

`factor_effects(results, metric)` codes the levels -1/+1 (fleet 20/30,
nearest/random, demand 0.8/1.2) and, for every replication ID present in all eight
scenarios, computes `effect_i = sum_s sign_s * y_{s,i} / 4`: a main effect is
mean(high) - mean(low) and a two-factor interaction is half the change of one
factor's effect across the other's levels. Because of common random numbers these
per-replication contrasts are paired, and `inference.compute_confidence_interval`
over them gives the effect's Student's t interval. `experiment_plots.py` draws the
scenario intervals, the effects and the interaction plots.

## Files and verification

- `config.py`: validated parameters and the arithmetic-mean lognormal conversion.
- `scenarios.py`: five reusable presets, explicit validated overrides and the
  480/60-minute experiment configuration.
- `simulation.py`: arrival/customer processes, resources, records, immutable event
  snapshots, and automatic end-of-run invariant checks.
- `event_export.py`: opt-in serialization of raw event history, with no metrics.
- `metrics.py`: modular, unrounded customer means/counts, time averages, and rates.
- `main.py`: the command-line run and formatted statistics from `metrics.py`.
- `replications.py`, `test_replications.py`: seeded independent replications,
  CSV/JSON export and 15 tests.
- `test_warmup.py`: 9 warm-up configuration, windowed-metric and replication tests.
- `experiments.py`, `test_experiments.py`: 2x2x2 experiment runner, beta
  planning, interval/effect CSV outputs and 15 tests.
- `factor_analysis.py`, `test_factor_analysis.py`: paired 2^3 main/interaction
  effects, 7 tests.
- `experiment_plots.py`, `test_experiment_plots.py`: interval, effect and
  interaction figures, 2 headless tests.
- `test_waiting_metrics.py`: 8 tests for the Project 9 waiting-time metrics
  (abandoners, censoring, Little's law).
- `city_visualization.py`: Tkinter `CityViewer`, event normalization, CSV loading,
  and validated replay state; schematic display only.
- `test_simulation.py`: 70 core simulation tests.
- `test_scenarios.py`, `test_event_export.py`, `test_stress_simulation.py`: 21
  additional tests.
- `test_main.py`: 3 Week 1 queue-delay regressions.
- `test_city_visualization.py`: 5 replay-state, ordering, CSV, and validation tests;
  no GUI window is opened.
- `test_metrics.py`: 35 metric tests, including independent timestamp exposure
  checks, deterministic integrals, censoring, precision, reproducibility, and CLI.
- `dispatch.py`, `test_dispatch.py`: named drivers, coordinates, random/nearest
  dispatch and 48 tests.
- `test_distance_aware_pickup.py`: 35 optional pickup/configuration/integration tests.
- `simulation_plots.py`, `ridesharing_analysis.ipynb`: initial Q(t)/B(t) plots
  and Version 1 notebook; use a Jupyter-capable environment for the notebook.
  Actual unittest discovery passes **284 tests, 0 failures/errors/skips**.
- `.github/workflows/python-tests.yml`: CI on PRs and main pushes.
- [PROJECT_REQUIREMENTS.md](PROJECT_REQUIREMENTS.md): scope and completion checklist.
- [TEAM_HANDOFF.md](TEAM_HANDOFF.md): integration contract, measurement definitions,
  consumer guidance, limitations, implemented dispatch and pending team contracts.

Recovery checks also passed for direct/CSV replay, plot data/rendering and
headless controller behavior across all four policy/pickup combinations.
All five substantive cells in the existing notebook executed in a fresh kernel
using an existing isolated verification environment. GUI windows/rendering were
not exercised; broader GUI verification remains Person 3's task.

Default seed-42 output: 86 arrivals, 58 completed, 20 in service, 0 waiting, and 8
abandoned after 60 minutes. The engine validates conservation, lifecycle timing,
FIFO membership, driver ownership/capacity, and history consistency on each
successful `run()`. Invalid results raise `RuntimeError`; failed runs must be
discarded.

## Week 1 completed tasks

- [x] SimPy engine, Poisson arrivals, FIFO, patience/abandonment, uniform pickup,
  lognormal trips, request lifecycle and original deterministic CLI/API.

## Week 2 completed tasks

- [x] Person 1: event history/invariants, presets, CSV export, stress tests and CI.
- [x] Person 2: six finite-run metrics with denominators and censoring tests.
- [x] Person 3: Event Graph and initial Tkinter viewer with controls and replay.

The initial plots and Version 1 notebook subsequently merged in PR #8 are also
preserved; they are separate from the pending enhancements below.

## Person 1 Week 3 completed tasks

- [x] Driver identities/coordinates, customer pickups/destinations, random/nearest
  dispatch, driver location updates, FIFO/abandonment integration and dispatch tests.
- [x] Optional distance-aware pickup, default uniform mode and API/core compatibility.

See [DISPATCH_DESIGN.md](DISPATCH_DESIGN.md) for snapshots, eight RNG streams,
policy selection and usage. Configure both choices explicitly when needed:

```python
config = SimulationConfig(dispatch_policy="nearest", pickup_mode="distance_aware")
```

## Person 2 Week 3 tasks

- [x] Task 1: multiple independent replications, disjoint reproducible seed bundles,
  replication-level metrics, structured results and automated tests (`replications.py`).
- [ ] Task 2: 95% Student's t intervals, sample variance/standard error,
  beta-based replication counts and numerical tests; depends on Task 1.

No inference module is present yet. Its proposed interface is documented in
[TEAM_HANDOFF.md](TEAM_HANDOFF.md#15-week-3-team-task-separation).

## Person 1 Week 4 completed tasks

- [x] Warm-up window in configuration, metrics and replications.
- [x] 2x2x2 fleet/policy/demand experiment runner with replication and summary CSVs.
- [x] Event Graph pickup edge labelled by pickup mode.

## Person 3 Week 3 pending tasks

- [ ] Task 1: extend the existing notebook with the latest Event Graph,
  assumptions/distributions, metric explanations, executable examples and interfaces
  for future statistics.
- [ ] Task 2: review/improve existing 2D visualization; verify controls and
  direct/CSV replay across both policies/modes, adding appropriate regressions.

Preserve initial PR #4/#8 work. Do not automatically restore PR #11 enhancements.

## Following development stage

- [x] Fleet/demand/policy experiment orchestration (`experiments.py`): Person 1.
- [ ] Statistical comparison of the experiment results: Person 2 owns methods
  and analysis; Person 3 presents results.
- [ ] Factor analysis: Person 2, with Person 1 integrating configurations.
- [ ] Statistical notebook integration: Person 3, after Person 2's results.
- [ ] Final report: Person 1 coordinates; all contribute.
- [ ] Final presentation: Person 3 leads; all contribute.
- [ ] Final integration/submission verification: Person 1 leads; all review.

## Final submission requirements

- [ ] Review separate team PRs and verify the integrated code, dependencies and CI.
- [ ] Complete reproducible notebook/results, final report and presentation by
  **December 16, 2026**, checking the instructor's submission rubric.

[PROJECT_REQUIREMENTS.md](PROJECT_REQUIREMENTS.md) is the detailed checklist.
History grows with events; existing stress tests are bounded
(the longest horizon is 1440 simulated minutes). CSV exports contain raw data.
## Absolute Beta Precision

Following the instructor's clarification, beta is defined as an absolute error tolerance for the confidence interval half-width.

For average queue delay, the selected beta is 0.5 minutes (30 seconds).

Using 15 initial replications and a master seed of 12345:

- Confidence level: 95%
- Mean: 0.3919 minutes
- Standard deviation: 0.2886
- Standard error: 0.0745
- Confidence interval: [0.2320, 0.5517]
- Half-width: 0.1598 minutes
- Target beta: 0.5 minutes
- Additional replications required: 0
- Precision target met: Yes

The absolute precision target was satisfied for the tested configuration. All 257 automated tests passed, including the new default absolute beta regression test.