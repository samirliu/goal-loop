"""Observe a gap without naming a bug, a command, a test or a source file."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


class Discovery(unittest.TestCase):
    def test_path_observation_replays_the_syntax_but_not_a_customers_filename(self):
        from devtools.autonomy import discovery

        def audit(name, quoted):
            start = dict(request="Deliver " + quoted, initial_files={"tail.json":"missing"})
            row = dict(submission="s", build="old", files={name:"abc"}, independent_pass=True)
            return discovery.assess(discovery.observe(
                row, start, dict(files=[name], initial_files={}), "proof"
            ))

        known, = audit("private tail.json", '"private tail.json"')["findings"]
        self.assertFalse(known["reproduced"])
        problem = audit("private+tail.json", '"private+tail.json"')
        missing, = problem["findings"]
        self.assertFalse(missing["reproduced"])
        self.assertEqual(missing["kind"], "initial-coverage")
        self.assertNotIn("private", json.dumps(problem))
        self.assertEqual(problem["dispatches"], 0)
        self.assertNotIn("selected",problem)
        self.assertFalse(audit("../tail.json", '"../tail.json"')["findings"])

        # A changed recognizer can expose a new diagnostic without routing work.
        with patch.object(discovery.goal_review_history, 'entry', return_value={'initial_files':{}}):
            missed = audit("another+name.ext", '"another+name.ext"')
        self.assertTrue(missed['findings'][0]['reproduced'])
        self.assertEqual(missed['dispatches'], 0)
        self.assertNotIn("another", json.dumps(missed))


class Counterexamples(unittest.TestCase):
    def test_holdouts_have_positive_and_negative_controls_outside_the_developer_input(self):
        from devtools.autonomy import challenges, recursive

        root = Path(__file__).resolve().parents[1]
        cases = recursive.configuration(root / "devtools/self_cases/ordinary_losses.json")
        for key in ("entry-paths", "mixed-draft", "plan-paths", "review-recovery"):
            generated = challenges.examples(cases[key])
            self.assertGreaterEqual(len(generated), 4)
            self.assertGreaterEqual(len({str(x["expected"]) for x in generated}), 2)
            self.assertEqual(generated, challenges.examples(dict(edit=cases[key]["edit"])))

    @unittest.skipUnless(sys.platform == "darwin", "needs native source isolation")
    def test_owner_replays_the_same_unseen_cases_and_reports_regressions(self):
        from devtools.autonomy import artifacts, challenges, candidate

        original = Path(__file__).resolve().parents[1]
        spec = dict(edit=[["scripts/goal_review_history.py", "initial"]])
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder).resolve()
            root = work / "copy"
            artifacts.copy_sources(original, root, artifacts.development_digest(original))
            candidate.preflight(root, work)
            prior = challenges.assess(root, work, spec)
            self.assertTrue(prior["passed"])
            entry = root / spec["edit"][0][0]
            entry.write_text(entry.read_text().replace("request_names(request), *quoted", "[], *quoted"))
            result = challenges.assess(root, work, spec, parent=prior)
            self.assertEqual(result["inputs_sha"], prior["inputs_sha"])
            self.assertFalse(result["passed"])
            self.assertTrue(result["regressions"])
