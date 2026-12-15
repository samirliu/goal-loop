"""Calibrate the public operations and the independent answers separately."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CASES = Path(__file__).resolve().parents[1] / "devtools/live_cases"


class Cases(unittest.TestCase):
    def prepare(self, name):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.case = Path(tmp.name) / name
        shutil.copytree(CASES / name, self.case)
        self.project = self.case / "project"

    def grade(self, expected):
        result = subprocess.run(
            [sys.executable, "-BI", self.case / "grade.py", self.project], capture_output=True, text=True
        )
        self.assertEqual(result.returncode == 0, expected, result.stderr[-500:])
        if expected:
            subprocess.run([sys.executable, "-BI", "check.py"], cwd=self.project, check=True)

    def test_cash(self):
        self.prepare("cash-audit")
        data = self.project / "differences.tsv"
        data.write_text("id\torder\tnet\na\tX\t1210\nb\tY\t895\nd\tZ\t-99\n")
        self.grade(False)
        data.write_text("id\torder\tnet\na\tX\t895\nb\tY\t1210\nd\tZ\t-99\n")
        self.grade(True)

    def test_archive(self):
        for name in ["alpha", "beta"]:
            self.prepare("bulletins-" + name)
            data = self.project / "index.txt"
            lines = (self.project / "source.txt").read_text().splitlines()
            data.write_text("\n".join(lines))
            self.grade(False)
            data.write_text("\n".join(sorted(lines)))
            self.grade(True)

    @unittest.skipUnless(
        Path("/Applications/Google Chrome.app").exists()
        and Path("/opt/homebrew/lib/node_modules/@playwright/cli/node_modules/playwright-core").exists(),
        "local Chrome evaluation stack required",
    )
    def test_guide(self):
        self.prepare("guide-entrances")
        page = self.project / "index.html"
        self.grade(False)
        page.write_text(
            page.read_text().replace("visibility:hidden", "").replace("position:absolute;left:1000px", "")
        )
        self.grade(True)
        page.write_text(page.read_text().replace("button.onclick", "button.ondblclick"))
        self.grade(False)


class UnscriptedTrials(unittest.TestCase):
    def test_alternate_materials_and_rejections(self):
        from devtools.ordinary_holdout import prepare
        import json

        with tempfile.TemporaryDirectory() as temp:
            cases = Path(temp) / "unseen"
            prepare(cases)

            def grade(key, expected):
                case = cases / key
                result = subprocess.run(
                    [sys.executable, "-BI", case / "grade.py", case / "project"],
                    text=True,
                    capture_output=True,
                    timeout=30,
                )
                self.assertEqual(result.returncode == 0, expected, result.stderr[-500:])

            for key in "ABD":
                self.assertFalse(json.loads((cases / key / "task.json").read_bytes())["checks"])
            amounts = cases / "A/project/ledger.tsv"
            amounts.write_text(
                "account\tfirst_ref\tnet_cents\noak\tt71\t2512\npine\tt72\t2510\nbay\tt73\t-99\nelm\tt76\t0\n"
            )
            grade("A", True)
            amounts.write_text(amounts.read_text().replace("2512", "2511").replace("2510", "2511"))
            grade("A", False)
            brief = cases / "D/project/brief.md"
            text = (
                "Delta cancelled (R2, 2026-12-10). Indigo lab demo cleared for Thu 17 December (R2, 2026-12-10). "
                "Coral must wait for written privacy team consent. Neither a date nor consent is recorded (R3, 2026-12-12)."
            )
            brief.write_text(text)
            grade("D", True)
            brief.write_text(text + " No further approval is required.")
            grade("D", False)
            unknown = " Whether the written consent has been given — not recorded (R3, 2026-12-12)."
            brief.write_text(text + unknown)
            grade("D", True)
            for claim in (
                "Consent has been given.",
                "Consent has never been granted.",
                "Written consent was granted.",
                "Consent was denied.",
                "Whether consent has been given is confirmed.",
                "Consent has been given — not recorded.",
            ):
                brief.write_text(text + unknown + " " + claim)
                grade("D", False)
            if (
                Path("/Applications/Google Chrome.app").exists()
                and Path(
                    "/opt/homebrew/lib/node_modules/@playwright/cli/node_modules/playwright-core"
                ).is_dir()
            ):
                page = cases / "B/project/kiosk.html"
                grade("B", False)
                page.write_text(
                    page.read_text()
                    .replace("aside{position:absolute;", "aside{display:none;")
                    .replace("transform:translateX(170px)", "transform:none")
                )
                grade("B", True)
                page.write_text(
                    page.read_text().replace("addEventListener('click'", "addEventListener('dblclick'")
                )
                grade("B", False)

    def test_no_supplied_checker_and_calibrated_handover(self):
        from devtools.objective_trials import prepare
        import json

        with tempfile.TemporaryDirectory() as temp:
            cases = Path(temp) / "cases"
            prepare(cases)
            for key in "ABD":
                self.assertEqual(json.loads((cases / key / "task.json").read_bytes())["checks"], [])
                self.assertFalse(list((cases / key / "project").glob("*.py")))
            folder = cases / "D"
            project = folder / "project"
            correct = (
                "Alder cancelled under N2 dated Dec 11, superseding N1.\n\n"
                "Birch internal dry run cleared for Tuesday 15 Dec (N2).\n\n"
                "Cedar on hold pending written approval from Operations (N3, Dec 12)."
            )
            for body, valid in [
                (correct, True),
                (correct.replace("cancelled", "ship Monday"), False),
                (correct.replace("on hold pending", "cleared to proceed now without"), False),
                (correct.replace("Tuesday 15", "Monday 14"), False),
            ]:
                (project / "handover.md").write_text(body)
                result = subprocess.run(
                    [sys.executable, "-BI", folder / "grade.py", project], capture_output=True, text=True
                )
                self.assertEqual(result.returncode == 0, valid, result.stderr)
            (project / "handover.md").write_text(correct)
            (project / "notes.txt").write_text("revised source")
            result = subprocess.run(
                [sys.executable, "-BI", folder / "grade.py", project], capture_output=True
            )
            self.assertNotEqual(result.returncode, 0)
