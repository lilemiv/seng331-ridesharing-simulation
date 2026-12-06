"""Replication seeding, reproducibility, metric agreement and export checks."""

import csv
from dataclasses import FrozenInstanceError, asdict, replace
import json
from pathlib import Path
import random
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from config import SimulationConfig
from metrics import (
    abandonment_rate,
    average_queue_delay,
    average_time_in_system,
    driver_utilization,
    time_average_number_in_system,
    time_average_queue_length,
)
from replications import (
    CSV_COLUMNS,
    METRIC_NAMES,
    STREAM_NAMES,
    ReplicationResult,
    export_replications_csv,
    export_replications_json,
    replication_base_seed,
    replication_stream_seeds,
    run_replications,
)
from simulation import RideSharingSimulation


SHORT = SimulationConfig(duration_minutes=30.0)


class SeedAllocationTests(unittest.TestCase):
    def test_base_seed_formula(self):
        self.assertEqual(replication_base_seed(12345, 0), 12345)
        self.assertEqual(replication_base_seed(12345, 3), 12345 + 24)
        self.assertEqual(replication_stream_seeds(0, 2), tuple(range(16, 24)))

    def test_bundles_are_disjoint_across_replication_ids(self):
        for master in (0, 42, 12345):
            seeds = [seed for i in range(1000) for seed in replication_stream_seeds(master, i)]
            self.assertEqual(len(seeds), len(set(seeds)))

    def test_continued_batch_uses_new_ids_and_seeds(self):
        first = run_replications(SHORT, 3, master_seed=7)
        later = run_replications(SHORT, 2, master_seed=7, start_id=3)
        self.assertEqual([row.replication_id for row in later], [3, 4])
        used = {seed for row in first for seed in row.stream_seeds}
        self.assertFalse(used & {seed for row in later for seed in row.stream_seeds})
        self.assertEqual(first + later, run_replications(SHORT, 5, master_seed=7))

    def test_stream_seeds_match_engine_rng_initialization(self):
        result = run_replications(SHORT, 1, master_seed=99, start_id=4)[0]
        sim = RideSharingSimulation(replace(SHORT, random_seed=result.base_seed))
        attributes = ("rng", "patience_rng", "pickup_rng", "trip_rng", "driver_location_rng",
                      "pickup_location_rng", "destination_rng", "dispatch_rng")
        self.assertEqual(len(result.stream_seeds), len(STREAM_NAMES))
        for name, attribute, seed in zip(STREAM_NAMES, attributes, result.stream_seeds):
            expected = random.Random(seed)
            if name == "driver_location":
                for _ in range(SHORT.fleet_size):
                    expected.uniform(0.0, SHORT.city_width)
                    expected.uniform(0.0, SHORT.city_height)
            with self.subTest(stream=name):
                self.assertEqual(getattr(sim, attribute).getstate(), expected.getstate())

    def test_invalid_seed_inputs_rejected(self):
        for master in (-1, -12345, True, 1.5, "1"):
            with self.subTest(master=master), self.assertRaises(ValueError):
                run_replications(SHORT, 1, master_seed=master)
        for start in (-1, False, 0.0):
            with self.subTest(start=start), self.assertRaises(ValueError):
                run_replications(SHORT, 1, start_id=start)


class RunReplicationTests(unittest.TestCase):
    def test_same_master_seed_reproduces_results(self):
        config = SimulationConfig(duration_minutes=30.0, dispatch_policy="nearest",
                                  pickup_mode="distance_aware")
        self.assertEqual(run_replications(config, 3, master_seed=2026),
                         run_replications(config, 3, master_seed=2026))

    def test_replications_differ(self):
        rows = run_replications(SHORT, 3)
        self.assertEqual(len({(row.arrivals, row.time_avg_number_in_system) for row in rows}), 3)

    def test_replication_zero_matches_manual_run_exactly(self):
        row = run_replications(SimulationConfig(), 1, master_seed=42)[0]
        sim = RideSharingSimulation(SimulationConfig(random_seed=42))
        sim.run()
        T = sim.env.now
        delay = average_queue_delay(sim.requests)
        system = average_time_in_system(sim.requests)
        self.assertEqual((row.replication_id, row.base_seed, row.horizon, row.warmup), (0, 42, T, 0.0))
        self.assertEqual(row.config, asdict(sim.config))
        self.assertEqual((row.arrivals, row.completed, row.in_service_at_end,
                          row.waiting_at_end, row.abandoned), (86, 58, 20, 0, 8))
        self.assertEqual((row.avg_queue_delay, row.avg_queue_delay_count), (delay.mean, delay.count))
        self.assertEqual((row.avg_time_in_system, row.avg_time_in_system_count),
                         (system.mean, system.count))
        self.assertEqual(row.time_avg_queue_length, time_average_queue_length(sim.event_history, T))
        self.assertEqual(row.time_avg_number_in_system,
                         time_average_number_in_system(sim.event_history, T))
        self.assertEqual(row.driver_utilization, driver_utilization(sim.event_history, T, 20))
        self.assertEqual(row.abandonment_rate, abandonment_rate(sim.requests))
        self.assertEqual(row.abandonment_rate_count, 86)

    def test_each_replication_uses_fresh_config_and_ignores_input_seed(self):
        rows = run_replications(replace(SHORT, random_seed=1), 2, master_seed=5)
        self.assertEqual([row.config["random_seed"] for row in rows], [5, 13])
        self.assertEqual(rows, run_replications(replace(SHORT, random_seed=999), 2, master_seed=5))

    def test_single_replication(self):
        rows = run_replications(SHORT, 1)
        self.assertEqual(len(rows), 1)
        self.assertIsInstance(rows[0], ReplicationResult)
        with self.assertRaises(FrozenInstanceError):
            rows[0].arrivals = 0

    def test_invalid_replication_counts_rejected(self):
        for n in (0, -1, True, False, 2.0, None):
            with self.subTest(n=n), self.assertRaises(ValueError):
                run_replications(SHORT, n)
        with self.assertRaises(TypeError):
            run_replications(asdict(SHORT), 1)

    def test_empty_customer_populations_are_none_not_zero(self):
        with patch.object(random.Random, "expovariate", return_value=10.0):
            row = run_replications(SimulationConfig(duration_minutes=0.5), 1)[0]
        self.assertEqual(row.arrivals, 0)
        self.assertIsNone(row.avg_queue_delay)
        self.assertEqual(row.avg_queue_delay_count, 0)
        self.assertIsNone(row.avg_time_in_system)
        self.assertEqual(row.avg_time_in_system_count, 0)
        self.assertIsNone(row.abandonment_rate)
        self.assertEqual(row.abandonment_rate_count, 0)
        self.assertEqual(row.time_avg_queue_length, 0.0)


class ExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.results = run_replications(SHORT, 3, master_seed=11)

    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def test_csv_round_trip(self):
        path = self.root / "replications.csv"
        export_replications_csv(self.results, path)
        with path.open(newline="", encoding="utf-8") as source:
            reader = csv.DictReader(source)
            self.assertEqual(tuple(reader.fieldnames), CSV_COLUMNS)
            rows = list(reader)
        self.assertEqual(len(rows), len(self.results))
        for row, result in zip(rows, self.results):
            self.assertEqual(int(row["replication_id"]), result.replication_id)
            self.assertEqual(tuple(int(row[f"stream_seed_{name}"]) for name in STREAM_NAMES),
                             result.stream_seeds)
            self.assertEqual(int(row["config_random_seed"]), result.base_seed)
            self.assertEqual(row["config_dispatch_policy"], result.config["dispatch_policy"])
            for name in METRIC_NAMES:
                value = getattr(result, name)
                self.assertEqual(row[name], "" if value is None else repr(value))
                if value is not None:
                    self.assertEqual(float(row[name]), value)

    def test_csv_empty_input_writes_header_only(self):
        path = self.root / "empty.csv"
        export_replications_csv([], str(path))
        self.assertEqual(path.read_text(encoding="utf-8").strip(), ",".join(CSV_COLUMNS))

    def test_json_round_trip(self):
        path = self.root / "replications.json"
        export_replications_json(iter(self.results), path)
        rows = json.loads(path.read_text(encoding="utf-8"))
        rebuilt = [ReplicationResult(**{**row, "stream_seeds": tuple(row["stream_seeds"])})
                   for row in rows]
        self.assertEqual(rebuilt, self.results)


if __name__ == "__main__":
    unittest.main()
