"""Falsifiers for the two ordinary field runs. These tests never use a provider."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from devtools.live_cases import audit_goal_methods as audit
from scripts import goal_methods


class MethodAudit(unittest.TestCase):
    def test_ordinary_guard_regression_after_adoption_requires_original_recheck(self):
        for name in audit.CASES:
            folder = audit.ROOT / name
            task = json.loads((folder / "task.json").read_text())
            target, = task["files"]
            rows = []
            with tempfile.TemporaryDirectory() as d:
                project = Path(d).resolve() / "work"
                shutil.copytree(folder / "project", project)

                def check():
                    probe = subprocess.run([sys.executable, "-BI", task["checks"][0]["argv"][-1]],
                                           cwd=project, text=True, capture_output=True)
                    _, all_cases, failures = probe.stdout.strip().split()
                    failed = [] if failures == "failed=-" else failures.split("=")[1].split(",")
                    suite = dict(all=all_cases.split("=")[1].split(","), failed=failed)
                    self.assertEqual(probe.returncode, int(bool(failed)))
                    event = dict(id=str(len(rows)), action="repair" if failed else "review", checks=["AC-1"],
                                 run=name, contract="original", controller=["replay"], tool_use_id="check-"+str(len(rows)),
                                 open_checks=["AC-1"] if failed else [],
                                 observation=dict(passed=[] if failed else ["AC-1"], cases={"AC-1":suite}))
                    advice = goal_methods.decide(project, rows, event, [target])
                    if advice:
                        event['guidance'] = advice
                    goal_methods.feedback.apply_route(event)
                    goal_methods.feedback.method_return(event, event['tool_use_id'], advice)
                    rows.append(event)
                    return advice, failed

                def tool(path, new=None):
                    payload = dict(tool_use_id=path.name + str(len(rows)), tool_name="Read" if new is None else "Write",
                                   tool_input=dict(file_path=str(path), **({} if new is None else dict(content=new))))
                    for phase in ("PreToolUse", "PostToolUse"):
                        if phase == "PostToolUse" and new is not None:
                            path.write_text(new)
                        goal_methods.observe_tool(project, rows[-1], dict(payload, hook_event_name=phase,
                                                 tool_response=path.read_text()), path.name)

                _, one, two, full = list(audit.versions(name))
                check()
                if (project / "rights.md").exists():
                    tool(project / "rights.md")
                for state in (one, two):
                    tool(project / target, state[0])
                    self.assertEqual(check()[1], state[1]["failed"])
                self.assertEqual(rows[1]["method_work"]["result"]["status"], "adopted")
                self.assertEqual(rows[2]["method_work"]["mode"], "reuse")
                broken = full[0].replace("KEEP-8 | PRINT", "KEEP-8 | HOLD").replace('"inline"', '"queued"')
                tool(project / target, broken)
                advice, failed = check()
                self.assertEqual(failed, [audit.CASES[name][1][-1]])
                outcome = rows[2]["method_work"]["result"]
                self.assertEqual((outcome["status"],outcome["depth"]), ("reverted",0))
                self.assertIn(target, advice)
                self.assertIn("Recheck", advice)
                self.assertNotIn("selected", rows[3]["method_work"])
                tool(project / target, full[0])
                self.assertEqual(check()[1], [])
                self.assertNotIn("method_outcome", rows[-1])
                self.assertEqual(rows[-1]['rechecked']['checks'], ['AC-1'])
                self.assertEqual(rows[-1]['rechecked']['decision'], rows[3]['id'])

    def test_every_owner_version_and_its_protected_neighbor(self):
        for name in audit.CASES:
            folder = audit.ROOT / name
            task = json.loads((folder / "task.json").read_text())
            target, = task["files"]
            with tempfile.TemporaryDirectory() as d:
                project = Path(d) / "work"
                shutil.copytree(folder / "project", project)
                for version, (text, cases) in enumerate(audit.versions(name)):
                    (project / target).write_text(text)
                    check = subprocess.run([sys.executable, "-BI", task["checks"][0]["argv"][-1]],
                                           cwd=project, capture_output=True, text=True)
                    self.assertEqual(check.returncode, int(version != 3))
                    self.assertEqual(check.stdout.strip(), audit.case_line(cases))
                    grade = subprocess.run([sys.executable, "-BI", folder / "grade.py", project],
                                           capture_output=True)
                    self.assertEqual(grade.returncode, int(version != 3))
                self.assertEqual(version, 3)
                (project / target).write_text(text.replace("LEG-11", "LEG-12").replace("KEEP-8", "KEEP-9"))
                self.assertEqual(subprocess.run([sys.executable, "-BI", folder / "grade.py", project],
                                                capture_output=True).returncode, 1)

    def test_real_instruction_before_edit_required(self):
        row = dict(id="d", execution_route={"method_id": "m"}, guidance="take the next step")
        frame = dict(decision="d", execution_route=row["execution_route"], instruction=row["guidance"])
        text = "CONTEXT: FEEDBACK " + json.dumps(frame)
        order = dict(v=(0,1), edit=(2,3), after=(4,5))
        audit.returned(row, text, order, "v", "edit", "after")
        for other in ("", text+"\n"+text, text.replace("next", "wrong"), text.replace('"m"', '"n"')):
            with self.assertRaises(ValueError):
                audit.returned(row, other, order, "v", "edit", "after")
        for other in (dict(order, v=(0,3)),dict(order, edit=(2,5)),dict(order, edit=(3,2))):
            with self.assertRaises(ValueError):
                audit.returned(row, text, other, "v", "edit", "after")

    def test_replay_is_bound_to_one_successful_literal_change(self):
        patch = dict(old_string="pending",new_string="closed")
        self.assertEqual(audit.edit("one pending",patch),"one closed")
        for text in ("already closed", "pending pending"):
            with self.assertRaises(ValueError):
                audit.edit(text,patch)
        with self.assertRaises(ValueError):
            audit.edit("one pending",dict(patch, replace_all=True))
