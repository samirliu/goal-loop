"""Single-fact counterexamples for physical business loops versus host callbacks."""
import json
from pathlib import Path
import tempfile
import unittest

import measure


class LoopEvidence(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.out = Path(self.temp.name).resolve()
        self.project = self.out/"project"
        self.host = self.project/".goal/evidence/host"
        self.host.mkdir(parents=True)
        self.events = []
        self.files = ["ledger.py","match.py","close.py","close.json"]
        self.initial = {p:dict(sha256=measure.text_hash("seed")) for p in self.files}
        self.save(self.out/"freeze.json",dict(initial_files=self.initial))
        self.save(self.out/"authorization.json",dict(files=self.files, checks=[
            dict(argv=["PYTHON","-BI","accept.py",s]) for s in ("ledger","match","close")]))
        self.save(self.out/"session.json",dict(session="native-fixture"))

    def save(self,path,data):
        path.write_text(json.dumps(data))

    def call(self, ident, name, args, start, end, error=False, content="ok"):
        for at,event in [(start,dict(type="tool_use_complete",toolName=name,input=args)),
                         (end,dict(type="tool_result",isError=error,content=content))]:
            self.events.append(dict(at=at,direction="received",event=dict(event,toolUseId=ident)))

    def write(self, ident,path,value,start,error=False):
        self.call(ident,"Write",dict(file_path=str(self.project/path),content=value),start,start+.2,error)

    def check(self, ident,stage,start,error=False):
        self.call(ident,"Bash",dict(command="python3 -BI accept.py "+stage),start,start+.3,error,
                  "GOAL_CASES all=test failed="+("test" if error else "-"))

    def measure(self):
        (self.out/"native-ws.jsonl").write_text("".join(json.dumps(e)+"\n" for e in sorted(self.events,key=lambda r:r["at"])))
        return measure.measure(self.out)

    def test_new_bytes_same_scope_after_failure_and_independent_stages(self):
        self.write("w1","ledger.py","first",1)
        self.check("q1","ledger",2,True)
        self.write("w2","ledger.py","second",3)
        self.check("q2","ledger",4)
        self.events.extend(self.events[-2:])  # native receipt replay
        self.write("same","ledger.py","second",5)
        self.check("duplicate","ledger",6)
        self.write("unrelated","close.py","intermediate",7)
        self.check("wrong-stage","match",8)
        self.write("denied","match.py","never-saved",9,True)
        self.check("denied-write","match",10)
        self.write("w3","match.py","matched",11)
        self.check("q3","match",12)
        self.write("w4","close.json","[]",13)
        self.check("raced","close",13.1)
        self.check("q4","close",14)
        got = self.measure()
        self.assertEqual([v["check"] for v in got["incremental_evidence"]],["q1","q2","q3","q4"])
        self.assertTrue(got["three_distinct_stages_individually_verified"])
        [repair] = got["corrective_evidence"]
        self.assertEqual(repair["check"],"q2")
        self.assertEqual([w["id"] for w in repair["prior_failures"][0]["writes"]],["w2"])

    def test_group_fail_is_not_pass_even_if_execution_code_is_zero(self):
        self.write("w1","match.py","v1",1)
        self.call("q1","Bash",dict(command="original-group-argv"),2,2.5)
        self.write("w2","match.py","v2",3)
        self.check("cached","match",4,True)
        self.check("q2","match",5)
        snapshots = [{p:[420,measure.text_hash(v if p=="match.py" else "seed")] for p in self.files} for v in ("v1","v2")]
        all_ids=["AC-1","AC-2","AC-3"]
        def record(ident,selection,idx,checks,passed):
            return dict(source="tool",tool_use_id=ident,selection=selection,files=snapshots[idx],
                        checks=checks,observation=passed,code=0)
        events=[record("q1","all",0,all_ids,["AC-1","AC-3"]),dict(source="stop"),
                dict(record("cached","2",1,["AC-2"],[]),evidence={"AC-2":"prior"}),
                record("q2","2",1,["AC-2"],["AC-2"])]
        self.save(self.host/"desktop-delivery.json",dict(payload=dict(decisions=events,rounds=2,turn=dict(session="native-fixture"))))
        got = self.measure()
        self.assertEqual(got["incremental_cycles"],2)
        self.assertEqual(got["incremental_evidence"][0]["stages"]["match"],"fail")
        self.assertEqual(got["corrective_cycles"],1)
        self.assertEqual(got["host"]["desktop_stop_decisions"],1)
        self.assertEqual(got["host"]["desktop_continuations"],2)
        self.assertEqual(got["stages_individually_tested_on_changed_artifacts"],["match"])

    def test_opaque_edit_leaves_count_lower_bound(self):
        self.call("edit","Edit",dict(file_path="ledger.py",old_string="seed",new_string="new"),1,1.1)
        self.check("check","ledger",2)
        got=self.measure()
        self.assertEqual(got["incremental_cycles"],0)
        self.assertIsNone(got["three_distinct_increments_verified"])
        self.assertEqual(got["unverified"][0]["call"],"check")

    def test_reverted_phase_is_not_a_business_change_and_wrong_scope_does_not_consume_the_right_one(self):
        self.write("temporary","ledger.py","temporary",1)
        self.write("undo","ledger.py","seed",2)
        self.write("real","match.py","changed",3)
        self.check("wrong","ledger",4)
        self.check("right","match",5)
        self.assertEqual([e["check"] for e in self.measure()["incremental_evidence"]],["right"])

    def test_ordinary_bound_full_gate_includes_only_original_business_criteria(self):
        self.write("w","ledger.py","change",1)
        self.call("verify","Bash",dict(command="controller-verify"),2,2.2)
        self.save(self.host.parent/"verification-feedback.json",dict(observations=[dict(source="tool",tool_use_id="verify",
            controller=["claude","native-fixture","control"],checks=["AC-1","AC-2"],observation=[],artifact="original-gate-version",
            before=dict(requirements=["- AC-1 | deliver ledger | check: `python3 -BI accept.py ledger` | expected: exit=0",
                                      "- AC-2 | unrelated | check: `python3 other.py` | expected: exit=0"]))]))
        got=self.measure()
        self.assertEqual(got["incremental_cycles"],1)
        self.assertEqual(got["physical_checks"][0]["stages"],{"ledger":"fail"})
        self.assertFalse(got["physical_checks"][0]["individual"])


if __name__ == "__main__":
    unittest.main()
