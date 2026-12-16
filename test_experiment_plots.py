"""Headless rendering checks for the experiment figures."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from experiment_plots import (  # noqa: E402
    plot_factor_effects,
    plot_half_width_convergence,
    plot_interactions,
    plot_scenario_intervals,
    save_experiment_figures,
)
from experiments import all_factor_effects, experiment_base_config, run_experiment  # noqa: E402


class ExperimentPlotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        config = experiment_base_config(duration_minutes=40.0, warmup_minutes=10.0)
        cls.results = run_experiment(3, master_seed=8, base_config=config)
        cls.effects = all_factor_effects(cls.results)

    def tearDown(self):
        plt.close("all")

    def test_each_figure_renders(self):
        metric = "avg_waiting_time"
        figures = [
            plot_scenario_intervals([("pilot", self.results), ("final", self.results)],
                                    metric, beta=0.1),
            plot_factor_effects(self.effects, metric),
            plot_interactions(self.results, metric),
            plot_half_width_convergence(self.results[1], metric, beta=0.1),
        ]
        self.assertEqual(len(figures[1].axes[0].get_yticklabels()), 7)
        self.assertEqual(len(figures[2].axes), 2)
        for fig in figures:
            fig.canvas.draw()

    def test_save_writes_png_files(self):
        with TemporaryDirectory() as directory:
            written = save_experiment_figures(self.results, self.effects, directory,
                                              "avg_waiting_time")
            self.assertEqual(len(written), 3)
            for name in written:
                path = Path(directory) / Path(name).name
                self.assertTrue(path.exists() and path.stat().st_size > 0)


if __name__ == "__main__":
    unittest.main()
