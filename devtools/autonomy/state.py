"""Persistent admission, fencing and settlement for one authorized campaign."""

import json
import sqlite3
from contextlib import contextmanager

from scripts.goal_model_route import digest

from .evaluate import metrics, review_history


class State:
    def __init__(self, root, config=None, *, enrolled=False):
        self.root = root
        self.db = sqlite3.connect(root / "history.sqlite", isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS campaign(config TEXT, desired TEXT, epoch INTEGER, revision INTEGER);
        CREATE TABLE IF NOT EXISTS operation(id TEXT PRIMARY KEY, trigger TEXT UNIQUE, input TEXT,
            state TEXT, epoch INTEGER, receipt TEXT);
        CREATE TABLE IF NOT EXISTS batch(id TEXT PRIMARY KEY REFERENCES operation(id), descriptor TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS dispatch(id TEXT PRIMARY KEY REFERENCES operation(id), revision INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS submission(id TEXT PRIMARY KEY, backend TEXT, session TEXT,
            turn TEXT, action TEXT, request_sha TEXT);
        CREATE TABLE IF NOT EXISTS event(seq INTEGER PRIMARY KEY, at TEXT DEFAULT CURRENT_TIMESTAMP,
            kind TEXT, detail TEXT);
        """)
        with self.transaction():
            row = self.current()
            if not row:
                if config is None:
                    raise ValueError("unknown campaign")
                self.db.execute(
                    "INSERT INTO campaign VALUES (?, ?,0,0)",
                    (json.dumps(config), "ready" if enrolled else "running"),
                )
                self.record("enroll" if enrolled else "start", digest(config))
            self.config = json.loads(self.current()["config"])
            if config is not None and self.config != config:
                raise ValueError("configuration conflict")

    @contextmanager
    def transaction(self):
        # Publication and receipt settlement share a single owner fence.
        if self.db.in_transaction:
            yield
            return
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def current(self):
        return self.db.execute("SELECT * FROM campaign").fetchone()

    def record(self, kind, detail):
        self.db.execute("INSERT INTO event(kind,detail) VALUES (?,?)", (kind, json.dumps(detail)))

    def control(self, action):
        desired = {"pause": "paused", "resume": "running", "stop": "stopped"}[action]
        with self.transaction():
            old = self.current()["desired"]
            if old == desired:
                return
            if old in ("stopped", "finished"):
                raise ValueError("terminal campaign")
            if old == "ready" and action != "stop":
                raise ValueError("awaiting an approved original submission")
            cap = self.config["continuation"].get("max_inputs")
            if (
                desired == "running"
                and cap
                and self.db.execute(
                    "SELECT count(*) FROM operation WHERE state IN ('fulfilled','failed')"
                ).fetchone()[0]
                >= cap
            ):
                desired = "finished"
            self.db.execute("UPDATE campaign SET desired=?, revision=revision+1", (desired,))
            self.record(action, desired)

    def acquire(self):
        with self.transaction():
            self.db.execute("UPDATE campaign SET epoch=epoch+1")
            self.db.execute("UPDATE operation SET state='reconciling' WHERE state IN ('sending','in_flight')")
            self.epoch = self.current()["epoch"]
            self.record("owner", self.epoch)

    def guard(self):
        row = self.current()
        if row["epoch"] != self.epoch or row["desired"] != "running":
            raise ValueError("inactive owner")

    def dispatch_current(self, op):
        return bool(
            self.db.execute(
                "SELECT 1 FROM dispatch d, campaign c WHERE d.id=? AND c.desired='running' "
                "AND c.revision=d.revision",
                (op,),
            ).fetchone()
        )

    def launch_refused(self, op, number):
        """Only the owner that observed the failed exec can release its sending intent."""
        with self.transaction():
            if self.current()["epoch"] != self.epoch:
                raise ValueError("inactive owner")
            row = self.db.execute(
                "UPDATE operation SET state='reserved', receipt=NULL "
                "WHERE id=? AND epoch=? AND state='sending'",
                (op, self.epoch),
            )
            if row.rowcount != 1:
                raise ValueError("operation may already be in flight")
            self.db.execute("DELETE FROM dispatch WHERE id=?", (op,))
            self.record("not-launched", {"operation": op, "errno": number})

    def admit(self, key, sha, *, batch=None):
        with self.transaction():
            self.guard()
            prior = self.db.execute("SELECT * FROM operation WHERE trigger=?", (key,)).fetchone()
            if prior:
                if prior["input"] != sha:
                    raise ValueError("trigger conflict")
                return prior["id"]
            if self.config.get("schema_version") == 2 and batch is None:
                raise ValueError("confirmed source required")
            cap = self.config["continuation"].get("max_inputs")
            if cap is not None and self.db.execute("SELECT count(*) FROM operation").fetchone()[0] >= cap:
                raise ValueError("input limit")
            op = digest([self.config["id"], key, sha])
            self.db.execute(
                "INSERT INTO operation VALUES (?,?,?,'reserved',?,NULL)", (op, key, sha, self.epoch)
            )
            if batch is not None:
                self.db.execute("INSERT INTO batch VALUES (?,?)", (op, json.dumps(batch)))
            self.record("reserved", op)
            return op

    def transition(self, op, target, receipt=None):
        legal = {
            "reserved": ("sending",),
            "sending": ("in_flight", "reconciling"),
            "in_flight": ("reconciling", "fulfilled", "failed"),
            "reconciling": ("fulfilled", "failed"),
        }
        with self.transaction():
            # A late receipt can close an existing ticket even after stop. The
            # owner fence still applies and no new work is authorized.
            if target in ("in_flight", "reconciling", "fulfilled", "failed"):
                if self.current()["epoch"] != self.epoch:
                    raise ValueError("inactive owner")
            else:
                self.guard()
            prior = self.db.execute("SELECT * FROM operation WHERE id=?", (op,)).fetchone()
            if not prior:
                raise ValueError("unknown operation")
            if prior["state"] == target and json.loads(prior["receipt"] or "null") == receipt:
                return
            if target not in legal.get(prior["state"], ()) or (
                target in ("fulfilled", "failed") and not receipt
            ):
                raise ValueError("invalid transition")
            if target == "sending":
                self.db.execute("INSERT INTO dispatch SELECT ?,revision FROM campaign", (op,))
            self.db.execute(
                "UPDATE operation SET state=?,epoch=?,receipt=? WHERE id=?",
                (target, self.epoch, json.dumps(receipt), op),
            )
            self.record(target, op)
            cap = self.config["continuation"].get("max_inputs")
            if (
                cap
                and self.db.execute(
                    "SELECT count(*) FROM operation WHERE state IN ('fulfilled','failed')"
                ).fetchone()[0]
                == cap
            ):
                self.db.execute("UPDATE campaign SET desired='finished' WHERE desired='running'")
            # The native request terminated. Settle it once and fence later
            # work in the same transaction. A late reply cannot pause a new
            # control revision, reopen a finished budget or undo a stop.
            if (
                target == "failed"
                and isinstance(receipt, dict)
                and receipt.get("state") == "native-error"
                and receipt.get("failure_kind") == "quota"
                and self.dispatch_current(op)
            ):
                self.control("pause")
                self.record("waiting_quota", {"operation": op, "revision": self.current()["revision"]})

    def status(self, history=False):
        row = dict(self.current())
        row.pop("config")
        row["objective"] = self.config["objective"]
        row["operations"] = [dict(r) for r in self.db.execute("SELECT * FROM operation")]
        results = []
        for op in row["operations"]:
            op["receipt"] = json.loads(op["receipt"] or "null")
            if op["state"] in ("fulfilled", "failed") and isinstance(op["receipt"], dict):
                results.append(op["receipt"])
        if count := self.config["continuation"].get("max_inputs"):
            row["metrics"] = metrics(results, count)
        elif row["operations"]:
            row["metrics"] = metrics(results, len(row["operations"]))
        if self.config.get("schema_version") == 2:
            spec = self.config["resolved"]
            row.update(
                request_sha=spec["request_sha"],
                policy_sha=digest(spec["authority"]),
                trigger="confirmed-batch",
                source_id=spec["authority"]["source_id"],
                build=self.config["build"],
                selected=self.config["model"],
                remaining_inputs=max(0, count - len(row["operations"])) if count else None,
            )
        row["unsettled"] = [
            op["id"] for op in row["operations"] if op["state"] in ("sending", "in_flight", "reconciling")
        ]
        row["phase"] = (
            "draining"
            if row["unsettled"] and row["desired"] != "running"
            else "waiting"
            if row["desired"] == "running" and not row["unsettled"]
            else row["desired"]
        )
        if row["phase"] == "paused":
            held = self.db.execute(
                "SELECT detail FROM event WHERE kind='waiting_quota' ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            if held and json.loads(held["detail"])["revision"] == row["revision"]:
                row["phase"] = "waiting_quota"
        last = self.db.execute("SELECT * FROM event ORDER BY seq DESC LIMIT 1").fetchone()
        if last and last["kind"] == "blocked":
            row["blocked"] = json.loads(last["detail"])
        if history:
            row["review"] = review_history(row["operations"])
            row["history"] = [dict(r) for r in self.db.execute("SELECT * FROM event")]
        return row
