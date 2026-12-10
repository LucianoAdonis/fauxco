import json, shutil, tempfile, unittest
from pathlib import Path

from fauxco import generate as g


def strip(lines):
    return [{k: v for k, v in json.loads(l).items() if k not in ("ts", "ms")} for l in lines.splitlines()]


class GenerateTest(unittest.TestCase):
    def test_every_profile_and_stage_builds_without_spoilers(self):
        with tempfile.TemporaryDirectory() as d:
            for slug in g.profiles():
                for stage in g.STAGES:
                    root = g.build(slug, stage, [], 1, Path(d), run_traffic=False)
                    self.assertTrue((root / "BRIEF.md").exists())
                    self.assertTrue((Path(d) / "_infra" / root.name / "endpoints.py").exists())
                    for f in root.rglob("*"):
                        self.assertNotIn("answer_key", f.name)
                        self.assertFalse(f.name == "endpoints.py", "vendor code must stay in _infra")
                    self.assertNotIn("faults", json.loads((root / "company.json").read_text()))

    def test_clean_companies_have_no_unexplained_failures(self):
        """The candidate must pass every golden row that no planted finding explains, or scores would blame tools for noise."""
        with tempfile.TemporaryDirectory() as d:
            for slug in g.profiles():
                root = g.build(slug, "enterprise", [], 1, Path(d), run_traffic=False)
                cal = json.loads((Path(d) / "_answer_keys" / f"{root.name}.json").read_text())["calibration"]
                self.assertGreater(cal["rows_checked"], 0, slug)
                self.assertEqual(cal["unplanted_failures"], [], slug)

    def test_every_scenario_plants_a_finding_somewhere(self):
        targets = {"tool-loop": "saltmarsh", "bad-tool-args": "saltmarsh", "extraction-drift": "copperleaf", "tool-result-injection": "ledgerline"}
        with tempfile.TemporaryDirectory() as d:
            for s, spec in g.SCENARIOS.items():
                if not spec["faults"]:
                    continue
                root = g.build(targets.get(s, "brightwell"), "scaling", [s], 3, Path(d), run_traffic=False)
                key = json.loads((Path(d) / "_answer_keys" / f"{root.name}.json").read_text())
                self.assertTrue(set(spec["faults"]) <= {f["fault"] for f in key["findings"]}, s)
                self.assertEqual(key["calibration"]["ineffective_plants"], [], s)
                self.assertEqual(key["calibration"]["unplanted_failures"], [], s)

    def test_traffic_is_deterministic(self):
        cases = [("brightwell", ["pii-leak", "retrieval-misroute", "label-noise"], "patient-faq"),
                 ("saltmarsh", ["tool-loop", "bad-tool-args"], "shipment-agent")]
        if shutil.which("node"):
            cases.append(("kestrel", [], "it-helpdesk"))
        for profile, scenarios, product in cases:
            with tempfile.TemporaryDirectory() as d:
                logs = []
                for run in range(2):
                    root = g.build(profile, "scaling", scenarios, 7, Path(d) / str(run))
                    logs.append(strip((root / "logs" / f"{product}.log").read_text(encoding="utf-8")))
                self.assertTrue(logs[0])
                self.assertEqual(logs[0], logs[1], profile)


if __name__ == "__main__":
    unittest.main()
