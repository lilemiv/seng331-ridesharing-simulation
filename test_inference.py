"""Mathematical and behavioral unit tests for inference.py."""

import math
import unittest
from unittest.mock import patch

from config import SimulationConfig
from inference import (
    compute_confidence_interval,
    default_eight_scenarios,
    extract_metric_values,
    queue_delay_confidence_interval,
    required_replications_for_beta,
    sizing_and_update,
    student_t_ppf,
)
from replications import ReplicationResult


def _make_result(
    rep_id: int,
    avg_queue_delay: float | None = 5.0,
    driver_utilization: float = 0.6,
    abandonment_rate: float | None = 0.05,
) -> ReplicationResult:
    return ReplicationResult(
        replication_id=rep_id,
        base_seed=100 + 8 * rep_id,
        stream_seeds=tuple(100 + 8 * rep_id + k for k in range(8)),
        config={"fleet_size": 10},
        horizon=100.0,
        warmup=0.0,
        arrivals=50,
        completed=45,
        abandoned=5,
        in_service_at_end=0,
        waiting_at_end=0,
        avg_queue_delay=avg_queue_delay,
        avg_queue_delay_count=50 if avg_queue_delay is not None else 0,
        avg_time_in_system=12.0,
        avg_time_in_system_count=50,
        time_avg_queue_length=1.2,
        time_avg_number_in_system=3.4,
        driver_utilization=driver_utilization,
        abandonment_rate=abandonment_rate,
        abandonment_rate_count=50 if abandonment_rate is not None else 0,
    )


class TestInferenceMath(unittest.TestCase):
    def test_mean_std_se_and_ci_closed_form(self) -> None:
        # Data: [10.0, 12.0, 14.0] -> mean = 12.0, s^2 = ((4+0+4)/2) = 4.0 -> s = 2.0
        # n = 3, df = 2, SE = 2.0 / sqrt(3)
        data = [10.0, 12.0, 14.0]
        summary = compute_confidence_interval(data, metric="avg_queue_delay", confidence_level=0.95)

        expected_mean = 12.0
        expected_std = 2.0
        expected_se = 2.0 / math.sqrt(3.0)
        expected_t = student_t_ppf(0.975, df=2)
        expected_hw = expected_t * expected_se

        self.assertAlmostEqual(summary.mean, expected_mean, places=12)
        self.assertAlmostEqual(summary.std_dev, expected_std, places=12)
        self.assertAlmostEqual(summary.std_error, expected_se, places=12)
        self.assertAlmostEqual(summary.half_width, expected_hw, places=12)
        self.assertAlmostEqual(summary.ci_low, expected_mean - expected_hw, places=12)
        self.assertAlmostEqual(summary.ci_high, expected_mean + expected_hw, places=12)
        self.assertAlmostEqual(
            (summary.ci_high - summary.mean) - (summary.mean - summary.ci_low),
            0.0,
            places=12,
        )

    def test_zero_variance_gives_zero_half_width(self) -> None:
        summary = compute_confidence_interval([7.5, 7.5, 7.5, 7.5], metric="avg_queue_delay")
        self.assertEqual(summary.std_dev, 0.0)
        self.assertEqual(summary.std_error, 0.0)
        self.assertEqual(summary.half_width, 0.0)
        self.assertEqual(summary.ci_low, 7.5)
        self.assertEqual(summary.ci_high, 7.5)

    def test_student_t_ppf_symmetry_and_df_convergence(self) -> None:
        # Symmetry: t_{p, df} == -t_{1-p, df}
        t_high = student_t_ppf(0.975, df=10)
        t_low = student_t_ppf(0.025, df=10)
        self.assertAlmostEqual(t_high, -t_low, places=9)

        # As df increases, 97.5% quantile approaches normal z ~ 1.959964
        t_df5 = student_t_ppf(0.975, df=5)
        t_df200 = student_t_ppf(0.975, df=200)
        t_df10000 = student_t_ppf(0.975, df=10000)
        self.assertGreater(t_df5, t_df200)
        self.assertAlmostEqual(t_df200, 1.9718962236, places=7)
        self.assertAlmostEqual(t_df10000, 1.9599639845, places=3)

    def test_none_filtering_in_queue_delay(self) -> None:
        runs = [
            _make_result(0, avg_queue_delay=4.0),
            _make_result(1, avg_queue_delay=None),
            _make_result(2, avg_queue_delay=6.0),
        ]
        vals, missing = extract_metric_values(runs, "avg_queue_delay")
        self.assertEqual(vals, [4.0, 6.0])
        self.assertEqual(missing, 1)

        summary = queue_delay_confidence_interval(runs)
        self.assertEqual(summary.n_valid, 2)
        self.assertEqual(summary.n_missing, 1)
        self.assertAlmostEqual(summary.mean, 5.0, places=12)

    def test_required_replications_relative_and_absolute_modes(self) -> None:
        # mean = 10.0, std = 2.0, n = 4 -> SE = 1.0
        # For df=3, 95% CI t_crit ~ 3.182446 -> half_width ~ 3.182446
        summary = compute_confidence_interval([8.0, 9.0, 11.0, 12.0], metric="avg_queue_delay")

        # Relative beta=0.05 => target_hw = 0.05 * 10 = 0.5
        # scaled_n = 4 * (hw / 0.5)^2 => ceil(...)
        rel_target, rel_req, rel_add = required_replications_for_beta(summary, beta=0.05, mode="relative")
        self.assertAlmostEqual(rel_target, 0.5, places=12)
        expected_rel_req = max(4, math.ceil(4 * ((summary.half_width / 0.5) ** 2)))
        self.assertEqual(rel_req, expected_rel_req)
        self.assertEqual(rel_add, rel_req - 4)

        # Absolute beta=2.0 => target_hw = 2.0
        abs_target, abs_req, _ = required_replications_for_beta(summary, beta=2.0, mode="absolute")
        self.assertAlmostEqual(abs_target, 2.0, places=12)
        expected_abs_req = max(4, math.ceil(4 * ((summary.half_width / 2.0) ** 2)))
        self.assertEqual(abs_req, expected_abs_req)

    def test_sizing_and_update_appends_disjoint_replication_ids(self) -> None:
        initial = [_make_result(i, avg_queue_delay=10.0 + (i - 1.5)) for i in range(4)]
        cfg = SimulationConfig(fleet_size=10)

        fake_extra = [_make_result(4 + k, avg_queue_delay=10.0) for k in range(20)]
        with patch("inference.run_replications", return_value=fake_extra) as mock_run:
            res = sizing_and_update(
                initial_results=initial,
                metric="avg_queue_delay",
                beta=0.01,
                mode="relative",
                config=cfg,
                master_seed=999,
            )
            self.assertGreater(res.additional_replications, 0)
            mock_run.assert_called_once()
            _, kwargs = mock_run.call_args
            self.assertEqual(kwargs["start_id"], 4)
            self.assertEqual(kwargs["n_replications"], res.additional_replications)
            self.assertIsNotNone(res.updated_summary)

    def test_eight_scenarios_structure_and_validation(self) -> None:
        scenarios = default_eight_scenarios()
        self.assertEqual(len(scenarios), 8)
        unique_combos = {
            (s.fleet_size, s.dispatch_policy, s.demand_label) for s in scenarios
        }
        self.assertEqual(len(unique_combos), 8)

        with self.assertRaises(ValueError):
            compute_confidence_interval([1.0], metric="avg_queue_delay")
        with self.assertRaises(ValueError):
            required_replications_for_beta(
                compute_confidence_interval([1.0, 2.0], metric="avg_queue_delay"),
                beta=-0.1,
                mode="relative",
            )

    def test_default_beta_is_absolute(self) -> None:
        summary = compute_confidence_interval(
            [8, 9, 10, 11, 12]
        )

        target, required, additional = (
            required_replications_for_beta(
                summary, beta=0.5
            )
        )

        self.assertAlmostEqual(target, 0.5)
        self.assertEqual(required, 78)
        self.assertEqual(additional, 73)
if __name__ == "__main__":
    unittest.main()