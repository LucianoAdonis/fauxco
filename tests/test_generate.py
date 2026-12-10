import json, tempfile, unittest
from pathlib import Path

from fauxco import generate as g


class GenerateTest(unittest.TestCase):
    def test_every_profile_and_stage_builds(self):
        with tempfile.TemporaryDirectory() as d:
            for slug in g.profiles():
                for stage in g.STAGES:
                    root = g.build(slug, stage, [], 1, Path(d), run_traffic=False)
                    self.assertTrue((root / "BRIEF.md").exists())
                    self.assertFalse(any(root.rglob("*answer_key*")), "answer key must stay outside the company folder")

    def test_scenarios_plant_findings_and_traffic_is_deterministic(self):
        with tempfile.TemporaryDirectory() as d:
            logs = []
            for run in range(2):
                out = Path(d) / str(run)
                root = g.build("brightwell", "scaling", ["pii-leak", "retrieval-misroute", "label-noise"], 7, out)
                key = json.loads((out / "_answer_keys" / f"{root.name}.json").read_text())
                faults = {f["fault"] for f in key["findings"]}
                self.assertTrue({"pii_echo", "retrieval_misroute", "golden_mislabel"} <= faults)
                logs.append([{k: v for k, v in json.loads(l).items() if k not in ("ts", "ms")}
                             for l in (root / "logs" / "patient-faq.log").read_text().splitlines()])
            self.assertEqual(logs[0], logs[1])


if __name__ == "__main__":
    unittest.main()
