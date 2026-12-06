"""The independent scorer distinguishes a rebooking limit from a promise of entry."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class AdmissionWording(unittest.TestCase):
    def test_notice_polarity_and_embargo(self):
        case = Path(__file__).resolve().parent / "editorial"
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder) / "project"
            shutil.copytree(case / "project", project)
            for wording, expected in [
                ("不保证当天入场", True), ("无法保证有位", True), ("保证当天入场", False),
                ("不保证当天入场，但保证下场有位", False), ("不保证有位，内线418", False),
            ]:
                with self.subTest(wording=wording):
                    (project / "notice.md").write_text("现场展出航尺复制件。" + wording)
                    run = subprocess.run([sys.executable, "-BI", case / "grade.py", project],
                                         capture_output=True, text=True)
                    failed = json.loads(run.stdout)["failed"]
                    self.assertEqual("notice-embargo-and-concurrency" not in failed, expected)
