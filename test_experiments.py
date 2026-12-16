"""Factorial design, demand scaling, reproducibility and CSV output checks."""

from contextlib import redirect_stdout
import csv
from io import StringIO
from pathlib import Path
from statistics import fmean, stdev
from tempfile import TemporaryDirectory
import unittest

from config import SimulationConfig
from experiments import (
    CI_COLUMNS,
    EFFECT_COLUMNS,
    PLAN_COLUMNS,
    REPLICATION_CSV_COLUMNS,
    SUMMARY_COLUMNS,
    experiment_base_config,
    full_factorial_design,
    main,
    run_experiment,
    run_planned_experiment,
    summarize,
)
from replications import CSV_COLUMNS, METRIC_NAMES


SMALL = experiment_base_config(duration_minutes=40.0, warmup_minutes=10.0)


class DesignTests(unittest.TestCase):
    def test_eight_distinct_scenarios_with_expected_levels(self):
        design = full_factorial_design()
        self.assertEqual(len(design), 8)
        self.assertEqual(
            {(s.fleet_size, s.dispatch_policy, s.demand_scale) for s in design},
            {(f, p, d) for f in (20, 30) for p in ("nearest", "random") for d in (0.8, 1.2)},
        )
        self.assertEqual(len({s.name for s in design}), 8)

    def test_demand_scale_divides_interarrival_mean(self):
        base = experiment_base_config()
        for scenario in full_factorial_design():
            config = scenario.configure(base)
            with self.subTest(scenario=scenario.name):
                self.assertEqual(config.mean_interarrival_minutes, 0.75 / scenario.demand_scale)
                self.assertEqual(config.fleet_size, scenario.fleet_size)
                self.assertEqual(config.dispatch_policy, scenario.dispatch_policy)
                self.assertEqual((config.duration_minutes, config.warmup_minutes), (480.0, 60.0))
                self.assertEqual(config.pickup_mode, "distance_aware")
        self.assertEqual({s.configure(base).mean_interarrival_minutes
                          for s in full_factorial_design()}, {0.9375, 0.625})

    def test_base_settings_other_than_factors_are_kept(self):
        base = SimulationConfig(duration_minutes=50, mean_patience_minutes=4)
        config = full_factorial_design()[0].configure(base)
        self.assertEqual((config.duration_minutes, config.mean_patience_minutes), (50, 4))


class RunExperimentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.results = run_experiment(2, master_seed=77, base_config=SMALL)

    def test_reproducible(self):
        self.assertEqual(run_experiment(2, master_seed=77, base_config=SMALL), self.results)

    def test_common_random_numbers_across_scenarios(self):
        bundles = {tuple(rep.stream_seeds for rep in result.replications)
                   for result in self.results}
        self.assertEqual(len(bundles), 1)
        self.assertEqual([rep.replication_id for rep in self.results[0].replications], [0, 1])
        self.assertTrue(all(rep.warmup == 10.0 and rep.horizon == 40.0
                            for result in self.results for rep in result.replications))

    def test_summary_uses_mean_and_sample_std(self):
        result = self.results[0]
        row = summarize(result)
        values = [rep.driver_utilization for rep in result.replications]
        self.assertEqual(row["driver_utilization_mean"], fmean(values))
        self.assertEqual(row["driver_utilization_std"], stdev(values))
        self.assertEqual(row["driver_utilization_n"], 2)
        self.assertEqual(set(row), set(SUMMARY_COLUMNS))

    def test_invalid_inputs_rejected(self):
        with self.assertRaises(ValueError):
            run_experiment(0, base_config=SMALL)
        with self.assertRaises(ValueError):
            run_experiment(1, master_seed=-5, base_config=SMALL)


class CommandLineTests(unittest.TestCase):
    def test_small_run_writes_both_csv_files(self):
        with TemporaryDirectory() as directory:
            with redirect_stdout(StringIO()) as output:
                main(["--replications", "2", "--seed", "5", "--duration", "30",
                      "--warmup", "5", "--output-dir", directory, "--skip-beta"])
            root = Path(directory)
            with (root / "experiment_replications.csv").open(newline="", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                self.assertEqual(tuple(reader.fieldnames), REPLICATION_CSV_COLUMNS)
                replications = list(reader)
            with (root / "experiment_summary.csv").open(newline="", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                self.assertEqual(tuple(reader.fieldnames), SUMMARY_COLUMNS)
                summary = list(reader)
        self.assertEqual(REPLICATION_CSV_COLUMNS[4:], CSV_COLUMNS)
        self.assertEqual(len(replications), 16)
        self.assertEqual(len(summary), 8)
        self.assertEqual({row["scenario"] for row in replications},
                         {row["scenario"] for row in summary})
        self.assertTrue(all(row["config_warmup_minutes"] == "5.0" for row in replications))
        self.assertTrue(all(row["replications"] == "2" for row in summary))
        self.assertFalse(any(name.endswith(("_ci", "_low", "_high")) for name in SUMMARY_COLUMNS))
        for metric in METRIC_NAMES:
            self.assertIn(f"{metric}_std", SUMMARY_COLUMNS)
        self.assertIn("fleet20_nearest_demand0.8", output.getvalue())

    def test_default_run_writes_plan_intervals_and_effects(self):
        with TemporaryDirectory() as directory:
            with redirect_stdout(StringIO()) as output:
                results = main(["--replications", "3", "--seed", "5", "--duration", "60",
                                "--warmup", "10", "--beta", "0.5",
                                "--output-dir", directory])
            root = Path(directory)

            def read(name):
                with (root / name).open(newline="", encoding="utf-8") as f:
                    reader = csv.DictReader(f)
                    return tuple(reader.fieldnames), list(reader)

            ci_columns, intervals = read("experiment_confidence_intervals.csv")
            plan_columns, plan = read("replication_plan.csv")
            effect_columns, effects = read("factor_effects.csv")
        self.assertEqual((ci_columns, plan_columns, effect_columns),
                         (CI_COLUMNS, PLAN_COLUMNS, EFFECT_COLUMNS))
        self.assertEqual({row["stage"] for row in intervals}, {"pilot", "final"})
        self.assertEqual(len(intervals), 2 * 8 * len(METRIC_NAMES))
        self.assertEqual(len(plan), 8)
        self.assertTrue(all(row["meets_beta"] == "True" for row in plan))
        self.assertTrue(all(int(row["final_n"]) == len(results[0].replications)
                            for row in plan))
        self.assertEqual(len(effects), 7 * len(METRIC_NAMES))
        self.assertIn("Replication plan", output.getvalue())


class PlannedExperimentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.planned = run_planned_experiment(3, beta=0.3, master_seed=11, base_config=SMALL)

    def test_every_scenario_meets_beta_and_design_stays_balanced(self):
        planned = self.planned
        self.assertTrue(all(plan.meets_beta for plan in planned.plans))
        self.assertEqual({len(result.replications) for result in planned.final},
                         {planned.final_replications})
        self.assertGreaterEqual(planned.final_replications, 3)
        for plan in planned.plans:
            self.assertEqual(plan.pilot_interval.n_valid, 3)
            self.assertGreaterEqual(plan.required_from_pilot, 3)
            self.assertEqual(plan.final_interval.n_valid, planned.final_replications)

    def test_pilot_is_prefix_of_final_with_common_random_numbers(self):
        for pilot, final in zip(self.planned.pilot, self.planned.final):
            self.assertEqual(final.replications[:3], pilot.replications)
            self.assertEqual([rep.replication_id for rep in final.replications],
                             list(range(len(final.replications))))
        bundles = {tuple(rep.stream_seeds for rep in result.replications)
                   for result in self.planned.final}
        self.assertEqual(len(bundles), 1)

    def test_extension_matches_a_direct_run(self):
        n = self.planned.final_replications
        self.assertEqual(tuple(run_experiment(n, master_seed=11, base_config=SMALL)),
                         self.planned.final)

    def test_tight_beta_needs_more_replications(self):
        tight = run_planned_experiment(3, beta=0.15, master_seed=11, base_config=SMALL,
                                       max_replications=500)
        self.assertGreater(tight.final_replications, 3)
        self.assertGreater(tight.rounds, 0)
        self.assertTrue(all(plan.meets_beta for plan in tight.plans))

    def test_replication_cap_is_reported_not_exceeded(self):
        capped = run_planned_experiment(3, beta=0.05, master_seed=11, base_config=SMALL,
                                        max_replications=40)
        self.assertEqual(capped.final_replications, 40)
        self.assertFalse(all(plan.meets_beta for plan in capped.plans))

    def test_invalid_inputs(self):
        for kwargs in ({"pilot_replications": 1}, {"pilot_replications": 3, "beta": 0},
                       {"pilot_replications": 3, "metric": "nope"}):
            with self.assertRaises(ValueError):
                run_planned_experiment(base_config=SMALL, **kwargs)


if __name__ == "__main__":
    unittest.main()
