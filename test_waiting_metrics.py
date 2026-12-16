"""Project 9 waiting-time metrics: abandoners included, censoring, Little's law."""

from dataclasses import replace
import unittest

from config import SimulationConfig
from metrics import (
    SampleMean,
    average_queue_delay,
    average_rider_waiting_time,
    average_waiting_time,
    time_average_queue_length,
)
from replications import run_replications
from simulation import RideRequest, RideSharingSimulation


def mixed_requests():
    return [
        # Completed: waited 1, pickup ended at 4.
        RideRequest(1, 0.0, 9.0, service_start_time=1.0, pickup_completion_time=4.0,
                    completion_time=12.0, status="completed"),
        # Abandoned after its 2-minute patience.
        RideRequest(2, 1.0, 2.0, abandonment_time=3.0, status="abandoned"),
        # Assigned at 6, still in pickup at the horizon (censored for rider wait).
        RideRequest(3, 2.0, 9.0, service_start_time=6.0, status="in_service"),
        # Assigned at 5, picked up at 7, still on the trip.
        RideRequest(4, 4.0, 9.0, service_start_time=5.0, pickup_completion_time=7.0,
                    status="in_service"),
        # Still waiting at the horizon (censored everywhere).
        RideRequest(5, 9.0, 9.0),
    ]


class WaitingTimeDefinitionTests(unittest.TestCase):
    def test_queue_delay_includes_abandoners(self):
        # Delays 1, 2 (abandoned), 4, 1 -> mean 2.
        self.assertEqual(average_waiting_time(mixed_requests()), SampleMean(2.0, 4))
        # The legacy metric still excludes the abandoner: (1 + 4 + 1) / 3.
        self.assertEqual(average_queue_delay(mixed_requests()), SampleMean(2.0, 3))

    def test_rider_wait_runs_to_pickup_or_abandonment(self):
        # Waits 4 (to pickup), 2 (abandoned), 3 (to pickup); request 3 censored.
        self.assertEqual(average_rider_waiting_time(mixed_requests()), SampleMean(3.0, 3))

    def test_warmup_filters_by_arrival(self):
        self.assertEqual(average_waiting_time(mixed_requests(), 2.0), SampleMean(2.5, 2))
        self.assertEqual(average_rider_waiting_time(mixed_requests(), 2.0),
                         SampleMean(3.0, 1))

    def test_empty_and_censored_only(self):
        self.assertEqual(average_waiting_time([]), SampleMean(0.0, 0))
        self.assertEqual(average_rider_waiting_time([RideRequest(1, 0.0, 5.0)]),
                         SampleMean(0.0, 0))

    def test_ordering_against_other_waits_on_a_real_run(self):
        sim = RideSharingSimulation(SimulationConfig(duration_minutes=300))
        sim.run()
        wait = average_waiting_time(sim.requests)
        rider = average_rider_waiting_time(sim.requests)
        # Every served rider also waits for the pickup travel (at least 2 minutes).
        self.assertGreater(rider.mean, wait.mean + 2.0)
        self.assertGreaterEqual(wait.count, average_queue_delay(sim.requests).count)

    def test_littles_law_holds_only_with_abandoners(self):
        config = SimulationConfig(duration_minutes=20000, warmup_minutes=500)
        sim = RideSharingSimulation(config)
        sim.run()
        observed = [r for r in sim.requests if r.arrival_time >= config.warmup_minutes]
        rate = len(observed) / (sim.env.now - config.warmup_minutes)
        lq = time_average_queue_length(sim.event_history, sim.env.now, config.warmup_minutes)
        wait = average_waiting_time(sim.requests, config.warmup_minutes).mean
        legacy = average_queue_delay(sim.requests, config.warmup_minutes).mean
        self.assertAlmostEqual(rate * wait / lq, 1.0, delta=0.02)
        self.assertGreater(abs(rate * legacy / lq - 1.0), 0.05)


class ReplicationFieldTests(unittest.TestCase):
    def test_replication_fields_match_metric_functions(self):
        config = SimulationConfig(duration_minutes=120, warmup_minutes=20)
        row = run_replications(config, 1, master_seed=3)[0]
        sim = RideSharingSimulation(replace(config, random_seed=row.base_seed))
        sim.run()
        wait = average_waiting_time(sim.requests, 20)
        rider = average_rider_waiting_time(sim.requests, 20)
        self.assertEqual((row.avg_waiting_time, row.avg_waiting_time_count),
                         (wait.mean, wait.count))
        self.assertEqual((row.avg_rider_waiting_time, row.avg_rider_waiting_time_count),
                         (rider.mean, rider.count))

    def test_unobserved_population_is_none(self):
        row = run_replications(SimulationConfig(duration_minutes=0.001), 1)[0]
        self.assertIsNone(row.avg_waiting_time)
        self.assertIsNone(row.avg_rider_waiting_time)
        self.assertEqual(row.avg_waiting_time_count, 0)


if __name__ == "__main__":
    unittest.main()
