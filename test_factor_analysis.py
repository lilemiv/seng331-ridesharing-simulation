"""2^3 effect estimation, pairing by replication ID and design validation."""

from dataclasses import dataclass
from itertools import product
import unittest

from factor_analysis import FACTORS, factor_effects


@dataclass(frozen=True)
class Scenario:
    fleet_size: int
    dispatch_policy: str
    demand_scale: float


@dataclass(frozen=True)
class Rep:
    replication_id: int
    value: float | None


@dataclass(frozen=True)
class Result:
    scenario: Scenario
    replications: tuple[Rep, ...]


def synthetic(model, n=5, missing=()):
    """Exact y = model(signs, replication_id) for every design point."""
    results = []
    for fleet, policy, demand in product((20, 30), ("nearest", "random"), (0.8, 1.2)):
        scenario = Scenario(fleet, policy, demand)
        signs = tuple(f.sign(getattr(scenario, f.name)) for f in FACTORS)
        reps = tuple(Rep(i, None if (scenario, i) in missing else model(signs, i))
                     for i in range(n))
        results.append(Result(scenario, reps))
    return results


def by_factors(effects):
    return {effect.factors: effect for effect in effects}


class EffectEstimationTests(unittest.TestCase):
    def test_additive_model_recovers_main_effects(self):
        # y = 10 + 3a - 2b + 0.5c + replication noise shared by all scenarios.
        results = synthetic(lambda s, i: 10 + 3 * s[0] - 2 * s[1] + 0.5 * s[2] + i)
        effects = by_factors(factor_effects(results, "value"))
        self.assertEqual(len(effects), 7)
        # Main effect = mean(high) - mean(low) = 2 * coefficient.
        self.assertAlmostEqual(effects[("fleet_size",)].estimate, 6.0)
        self.assertAlmostEqual(effects[("dispatch_policy",)].estimate, -4.0)
        self.assertAlmostEqual(effects[("demand_scale",)].estimate, 1.0)
        for key, effect in effects.items():
            if len(key) > 1:
                self.assertAlmostEqual(effect.estimate, 0.0)
        # Shared replication noise cancels in the paired contrast.
        self.assertAlmostEqual(effects[("fleet_size",)].interval.half_width, 0.0)
        self.assertTrue(effects[("fleet_size",)].significant)

    def test_interaction_terms(self):
        results = synthetic(lambda s, i: 1.5 * s[0] * s[2] + 0.25 * s[0] * s[1] * s[2]
                            + (0.01 * i if s[0] > 0 else 0.0))
        effects = by_factors(factor_effects(results, "value"))
        self.assertAlmostEqual(effects[("fleet_size", "demand_scale")].estimate, 3.0, places=9)
        self.assertAlmostEqual(
            effects[("fleet_size", "dispatch_policy", "demand_scale")].estimate, 0.5,
            places=9)
        self.assertAlmostEqual(effects[("dispatch_policy", "demand_scale")].estimate, 0.0,
                               places=9)
        self.assertEqual(effects[("fleet_size", "demand_scale")].order, 2)

    def test_matches_difference_of_level_means(self):
        results = synthetic(lambda s, i: (s[0] + 2) ** 2 * (1 + i) + s[2] * i)
        effect = by_factors(factor_effects(results, "value"))[("demand_scale",)]
        high = [rep.value for r in results if r.scenario.demand_scale == 1.2
                for rep in r.replications]
        low = [rep.value for r in results if r.scenario.demand_scale == 0.8
               for rep in r.replications]
        self.assertAlmostEqual(effect.estimate, sum(high) / len(high) - sum(low) / len(low))

    def test_only_replications_observed_everywhere_are_paired(self):
        missing = {(Scenario(20, "nearest", 0.8), 0)}
        results = synthetic(lambda s, i: s[0] + i, n=4, missing=missing)
        effect = by_factors(factor_effects(results, "value"))[("fleet_size",)]
        self.assertEqual(effect.interval.n_valid, 3)

    def test_single_replication_has_no_interval(self):
        effect = by_factors(factor_effects(synthetic(lambda s, i: s[1], n=1),
                                           "value"))[("dispatch_policy",)]
        self.assertIsNone(effect.interval)
        self.assertIsNone(effect.significant)
        self.assertEqual(effect.estimate, 2.0)


class DesignValidationTests(unittest.TestCase):
    def test_incomplete_or_duplicate_design_rejected(self):
        results = synthetic(lambda s, i: 0.0)
        with self.assertRaises(ValueError):
            factor_effects(results[:-1], "value")
        with self.assertRaises(ValueError):
            factor_effects(results + results[:1], "value")

    def test_unknown_level_rejected(self):
        results = synthetic(lambda s, i: 0.0)
        results[0] = Result(Scenario(25, "nearest", 0.8), results[0].replications)
        with self.assertRaises(ValueError):
            factor_effects(results, "value")


if __name__ == "__main__":
    unittest.main()
