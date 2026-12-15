"""Protected replay on the actual module, using data from an observed entry decision."""

import sys
import unittest
from pathlib import Path

from scripts import goal_evidence


class EvidenceChannel(unittest.TestCase):
    def test_selection(self):
        name = "input." + suffix
        observed = goal_evidence.options(Path.cwd(), "Process " + name, {name: "0" * 64})
        self.assertTrue(observed["channel"] == expected, "EVIDENCE_CHANNEL_MISMATCH")
        self.assertTrue(observed["instruction"].strip())


if __name__ == "__main__":
    _, expected, suffix = sys.argv
    unittest.main(argv=[sys.argv[0]])
