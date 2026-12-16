"""Reproduce the observed advice decision with the installed implementation."""

import sys
import unittest

from scripts import goal_ordinary


class Intervention(unittest.TestCase):
    def test_observed_choice(self):
        if condition in ("review-copy", "review-handoff"):
            invitation = dict(
                role="reviewer",
                header="ticket",
                controller_action="dispatch header",
                ready_command="ready",
                prompt="ticket\nprotected assignment",
            )
            shown = goal_ordinary.controller_view(invitation)
            self.assertEqual(
                {k: shown.get(k) for k in ("role", "header", "controller_action")},
                {k: invitation[k] for k in ("role", "header", "controller_action")},
            )
            self.assertEqual(invitation["prompt"], "ticket\nprotected assignment")
            self.assertTrue("prompt" not in shown, "ACTION_LOSS")
            if condition == "review-handoff":
                self.assertIn("reader-evidence", goal_ordinary.ADVICE[condition], "ACTION_LOSS")
        elif condition == "repeat-check":
            message = goal_ordinary.repeat_advice(dict(reason_code="repeat-unchanged", mode="diagnostic"))
            self.assertIn("current failed observation", message, "ACTION_LOSS")
        else:
            message = goal_ordinary.entry_advice({"source.txt": "frozen"})
            self.assertIn(
                {
                    "entry-detour": "Use Read on the named project input",
                    "plan-before-read": "Read the existing .goal/work-plan.md",
                    "stamp-shape": "Each mechanical AC needs one check command",
                }[condition],
                message,
                "ACTION_LOSS",
            )


if __name__ == "__main__":
    _, condition = sys.argv
    unittest.main(argv=[sys.argv[0]])
