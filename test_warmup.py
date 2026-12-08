"""Warm-up configuration, windowed metrics and replication integration."""

import unittest

from config import SimulationConfig
from metrics import (
    SampleMean, abandonment_rate, average_queue_delay, average_time_in_system,
    driver_utilization, time_average_number_in_system, time_average_queue_length,
)
from replications import run_replications
from scenarios import (
    EXPERIMENT_DURATION_MINUTES, EXPERIMENT_WARMUP_MINUTES, SCENARIO_NAMES,
    get_experiment_config, get_scenario,
)
from simulation import RideRequest, RideSharingSimulation, SimulationEvent


def snapshot(sequence, time, q, b=0):
    return SimulationEvent(sequence, time, "arrival", None, None, None,
                           q + b, q, q + b, b, 0, 0)


# Q: 0 on [0,2), 3 on [2,5), 1 on [5,10]. B: 0, 1, 2 on the same intervals.
HISTORY = [snapshot(0, 0, 0), snapshot(1, 2, 3, 1), snapshot(2, 5, 1, 2)]


class WarmupConfigTests(unittest.TestCase):
    def test_default_is_zero_and_valid_values_accepted(self):
        self.assertEqual(SimulationConfig().warmup_minutes, 0.0)
        self.assertEqual(SimulationConfig(duration_minutes=480, warmup_minutes=60).warmup_minutes, 60)
        self.assertEqual(SimulationConfig(warmup_minutes=59.9).warmup_minutes, 59.9)

    def test_invalid_warmup_rejected(self):
        for value in (-1, -0.001, float("nan"), float("inf"), 60, 61, True, "5", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                SimulationConfig(warmup_minutes=value)

    def test_experiment_preset_leaves_named_presets_unchanged(self):
        config = get_experiment_config()
        self.assertEqual((config.duration_minutes, config.warmup_minutes),
                         (EXPERIMENT_DURATION_MINUTES, EXPERIMENT_WARMUP_MINUTES))
        self.assertEqual((config.duration_minutes, config.warmup_minutes), (480.0, 60.0))
        self.assertEqual(get_experiment_config(fleet_size=30).fleet_size, 30)
        for name in SCENARIO_NAMES:
            preset = get_scenario(name)
            self.assertEqual((preset.duration_minutes, preset.warmup_minutes), (60.0, 0.0))


class WindowedMetricTests(unittest.TestCase):
    def test_zero_start_matches_full_run_exactly(self):
        for config in (SimulationConfig(),
                       SimulationConfig(dispatch_policy="nearest", pickup_mode="distance_aware",
                                        mean_interarrival_minutes=0.4, random_seed=7)):
            sim = RideSharingSimulation(config)
            sim.run()
            T, history, requests = sim.env.now, sim.event_history, sim.requests
            with self.subTest(config=config):
                for start in (0, 0.0):
                    self.assertEqual(average_queue_delay(requests, start), average_queue_delay(requests))
                    self.assertEqual(average_time_in_system(requests, start),
                                     average_time_in_system(requests))
                    self.assertEqual(abandonment_rate(requests, start), abandonment_rate(requests))
                    self.assertEqual(time_average_queue_length(history, T, start),
                                     time_average_queue_length(history, T))
                    self.assertEqual(time_average_number_in_system(history, T, start),
                                     time_average_number_in_system(history, T))
                    self.assertEqual(driver_utilization(history, T, config.fleet_size, start),
                                     driver_utilization(history, T, config.fleet_size))

    def test_hand_computed_window_integral(self):
        # [4, 10]: Q area 3*1 + 1*5 = 8, B area 1*1 + 2*5 = 11, N area 19.
        self.assertAlmostEqual(time_average_queue_length(HISTORY, 10, 4), 8 / 6)
        self.assertAlmostEqual(time_average_number_in_system(HISTORY, 10, 4), 19 / 6)
        self.assertAlmostEqual(driver_utilization(HISTORY, 10, 2, 4), 11 / 12)
        self.assertAlmostEqual(time_average_queue_length(HISTORY, 10, 2), 14 / 8)
        self.assertAlmostEqual(time_average_queue_length(HISTORY, 10, 7), 1.0)

    def test_window_boundaries(self):
        self.assertEqual(time_average_queue_length(HISTORY, 10, 10), 0.0)
        with self.assertRaises(ValueError):
            time_average_queue_length(HISTORY, 10, 10.5)
        for start in (-1, float("nan"), float("inf"), True, "1"):
            with self.subTest(start=start), self.assertRaises(ValueError):
                time_average_queue_length(HISTORY, 10, start)
            with self.subTest(start=start), self.assertRaises(ValueError):
                average_queue_delay([], start)

    def test_customer_metrics_count_only_post_warmup_arrivals(self):
        requests = [
            RideRequest(1, 0.0, 9.0, service_start_time=3.0, completion_time=20.0,
                        status="completed"),
            RideRequest(2, 5.0, 9.0, service_start_time=6.0, completion_time=16.0,
                        status="completed"),
            RideRequest(3, 6.0, 1.0, abandonment_time=7.0, status="abandoned"),
            RideRequest(4, 8.0, 9.0, service_start_time=10.0, status="in_service"),
        ]
        self.assertEqual(average_queue_delay(requests, 5.0), SampleMean(1.5, 2))
        self.assertEqual(average_time_in_system(requests, 5.0), SampleMean(11.0, 1))
        self.assertAlmostEqual(abandonment_rate(requests, 5.0), 1 / 3)
        self.assertEqual(average_queue_delay(requests, 9.0), SampleMean(0.0, 0))
        self.assertEqual(abandonment_rate(requests, 9.0), 0.0)


class WarmupReplicationTests(unittest.TestCase):
    def test_replications_use_config_warmup(self):
        config = SimulationConfig(duration_minutes=90, warmup_minutes=30)
        row = run_replications(config, 1, master_seed=3)[0]
        sim = RideSharingSimulation(SimulationConfig(duration_minutes=90, warmup_minutes=30,
                                                     random_seed=3))
        sim.run()
        T, history = sim.env.now, sim.event_history
        delay = average_queue_delay(sim.requests, 30)
        self.assertEqual((row.horizon, row.warmup), (90.0, 30.0))
        self.assertEqual(row.config["warmup_minutes"], 30)
        self.assertEqual(row.arrivals, len(sim.requests))
        self.assertEqual((row.avg_queue_delay, row.avg_queue_delay_count), (delay.mean, delay.count))
        self.assertEqual(row.time_avg_queue_length, time_average_queue_length(history, T, 30))
        self.assertEqual(row.driver_utilization, driver_utilization(history, T, 20, 30))
        self.assertEqual(row.abandonment_rate, abandonment_rate(sim.requests, 30))
        self.assertEqual(row.abandonment_rate_count,
                         sum(r.arrival_time >= 30 for r in sim.requests))
        self.assertLess(row.abandonment_rate_count, row.arrivals)

    def test_zero_warmup_replication_matches_full_run(self):
        row = run_replications(SimulationConfig(), 1, master_seed=42)[0]
        self.assertEqual(row.warmup, 0.0)
        self.assertEqual((row.arrivals, row.abandonment_rate_count), (86, 86))
        self.assertAlmostEqual(row.driver_utilization, 0.8665, places=4)
        self.assertAlmostEqual(row.abandonment_rate, 8 / 86)


if __name__ == "__main__":
    unittest.main()
