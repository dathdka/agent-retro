"""Fisher one-sided p, keep/pending/remove decision, cost estimate."""
import json
import tempfile
import unittest
from pathlib import Path

from tests import _paths  # noqa: F401
from tests.case_builders import write_case
from retro_lib import cases, config, datastore, stats

P, F = "PASS", "FAIL"


class StatsTest(unittest.TestCase):
    def test_fisher_values(self):
        for args, want in (((5, 5, 0, 5), 0.004), ((4, 5, 0, 5), 0.024), ((3, 5, 0, 5), 0.083),
                           ((3, 3, 0, 3), 0.05), ((2, 3, 0, 3), 0.2)):
            self.assertAlmostEqual(stats.fisher_one_sided(*args), want, places=3, msg=args)

    def test_fisher_no_improvement_is_one(self):
        self.assertAlmostEqual(stats.fisher_one_sided(0, 3, 0, 3), 1.0)

    def d(self, before, after, worse=0, pending=0):
        return stats.decide(before, after, worse, pending, alpha=0.05, max_pending=2)["decision"]

    def test_decide(self):
        self.assertEqual(self.d([F, F, F], [P, P, P]), "keep")
        self.assertEqual(self.d([F, F, P], [P, P, F]), "pending")
        self.assertEqual(self.d([F, F, P], [F, P, F]), "remove")
        self.assertEqual(self.d([F, F, F], [P, P, P], worse=1), "remove")
        self.assertEqual(self.d([F, F, P], [P, P, F], pending=2), "remove")

    def test_decide_ignores_na_and_reports_n(self):
        got = stats.decide([F, "N/A", F, F], [P, P, "N/A", P], 0, 0, alpha=0.05, max_pending=2)
        self.assertEqual((got["decision"], got["n"]), ("keep", (3, 3)))

    def test_estimate_uses_history_median_or_default(self):
        tmp = Path(tempfile.mkdtemp())
        data = tmp / "data"
        datastore.init(data)
        p = tmp / "c.toml"
        p.write_text(f'data_dir = "{data}"\nclaude_config_dir = "{tmp}"\nmodel = "m"\neffort = "e"\n')
        cfg = config.load_config(p)
        case = cases.load_case(write_case(data / "cases", "c1"))
        got = stats.estimate(cfg, case, 5, ["before", "after"])
        self.assertEqual((got["runs"], got["basis"]), (10, "default"))
        self.assertAlmostEqual(got["usd"], 10 * 1.1)
        res = data / "results" / "c1"
        res.mkdir(parents=True)
        for i, c in enumerate((0.5, 0.7, 2.0)):
            (res / f"r{i}.meta.json").write_text(json.dumps({"status": "OK", "cost": c}))
        (res / "x.meta.json").write_text(json.dumps({"status": "NOT_RUNNABLE", "cost": 0.1}))
        got = stats.estimate(cfg, case, 3, ["before"])
        self.assertEqual((got["runs"], got["basis"]), (3, "history"))
        self.assertAlmostEqual(got["usd"], 2.1)


if __name__ == "__main__":
    unittest.main()
