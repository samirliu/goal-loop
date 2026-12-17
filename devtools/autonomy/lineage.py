"""Fenced transitions for a private trial store, independent of candidate code."""

import json

from scripts.goal_model_route import digest

from . import improve, versions
from .evaluate import facts
from .hosts import dispatch_evidence


def _action(action, prerequisite):
    # The same source edit can follow different decisions, including an
    # unrelated one. Bind the decision before the later guard is launched.
    return digest([action, prerequisite]) if prerequisite else digest(action)


def _development(use):
    prerequisite = {k: use.get(k) for k in ("activation", "plan", "selected", "prerequisites", "diagnosis")}
    return _action(dict(selected=use.get("selected"), patch=use.get("patch")), prerequisite)


class Lineage(versions.Versions):
    """A switch is provisional. Only a distinct, native use can confirm it."""

    def __init__(self, state):
        if state.config.get("mode") != "recursive":
            raise ValueError("isolated recursive trial required")
        super().__init__(state)
        state.db.executescript("""
            CREATE TABLE IF NOT EXISTS trial_use(
                activation INTEGER, receipt TEXT UNIQUE, session TEXT UNIQUE, submission TEXT UNIQUE,
                run TEXT UNIQUE, role TEXT, action TEXT, evidence TEXT);
            CREATE TABLE IF NOT EXISTS trial_verdict(
                plan TEXT PRIMARY KEY, parent INTEGER, candidate TEXT, decision TEXT, activation INTEGER, evidence TEXT);
            CREATE TABLE IF NOT EXISTS trial_comparison(
                plan TEXT, receipt TEXT UNIQUE, session TEXT UNIQUE, submission TEXT UNIQUE, run TEXT UNIQUE);
            CREATE TABLE IF NOT EXISTS trial_effect(
                activation INTEGER PRIMARY KEY, method TEXT, suffix TEXT);
            CREATE TABLE IF NOT EXISTS trial_withdrawal(
                version TEXT PRIMARY KEY, activation INTEGER, reason TEXT);
        """)

    def pointer(self):
        return current_pointer(self.state.db)

    def guard(self, expected, *, healthy=False):
        self.state.guard()
        if expected != self.pointer():
            raise ValueError("stale parent, owner or control revision")
        if healthy and not expected["healthy"]:
            raise ValueError("healthy parent required")
        if self.withdrawn():
            raise InterruptedError("withdrawn trial")

    def withdrawn(self):
        marker = self.state.root / "STOP"
        return marker.exists() or marker.is_symlink()

    def bootstrap(self, version):
        with self.state.transaction():
            self.guard(None)
            if version != self.state.config["bootstrap"]:
                raise ValueError("unregistered initial version")
            return self._switch(version, None, digest(["bootstrap", self.state.config, version]))

    def _fresh(self, row):
        keys = tuple(row.get(k) for k in ("receipt", "session", "submission", "control_run"))
        if not all(keys):
            raise ValueError("incomplete native receipt")
        for table in ("trial_use", "trial_comparison"):
            if self.state.db.execute(
                f"SELECT 1 FROM {table} WHERE receipt=? OR session=? OR submission=? OR run=?", keys
            ).fetchone():
                raise ValueError("duplicate native receipt")
        return keys

    def confirm(self, expected, loaded, row, *, role="baseline"):
        """Accept only owner-reconstructed receipts. An install, route or model reply alone cannot count."""
        with self.state.transaction():
            self.guard(expected)
            manifest = versions.verify(self.state.root, expected["version"])
            host = row.get("host")
            route = self.state.config["route"]
            if (
                row.get("verified") is not True or not row.get("action")
                or host != "cc-haha" or row.get("route_sha") != manifest["route_sha"]
                or row.get("engine_sha") != manifest["engine_sha"]
                or row.get("package_sha") != manifest["package_sha"][host]
                or row.get("adapter_sha") != manifest["adapter_sha"][host]
                or row.get("native_receipt", {}).get("session") != row.get("session")
                or not all(row.get("native_receipt", {}).get(k) for k in ("session", "instance", "turn", "events"))
                or facts(row)["Z"] is not True or row.get("qualified") is not True
                or role not in ("baseline", "confirmation", "restored", "continuation")
                or row.get("trial_route") != route
                or dispatch_evidence(row, must_report=True) != (host, route["model"])
            ):
                raise ValueError("unverified use")
            activation = expected["id"]
            verdict = self.state.db.execute(
                "SELECT plan FROM trial_verdict WHERE activation=? AND decision='eligible'", (activation,)
            ).fetchone()
            first = "baseline" if self.current()["parent"] is None else "confirmation" if verdict else "restored"
            if role != ("continuation" if expected["healthy"] else first):
                raise ValueError("unexpected use for this activation")
            if role in ("confirmation", "restored"):
                effect = self.predecessor(expected["origin"])
                channel, calls = row.get("channel"), row.get("advice_calls")
                if (not channel or not isinstance(calls, list) or not calls or not all(calls)
                        or row["action"] != dict(channel=channel, calls=calls)
                        or role == "confirmation" and (not effect or effect["method"] != channel)):
                    raise ValueError("unobserved intervention")
            keys = self._fresh(row)
            self._observe(activation, host, loaded, manifest["route_sha"], digest(row))
            self.state.db.execute(
                "INSERT INTO trial_use VALUES (?,?,?,?,?,?,?,?)",
                (activation, *keys, role, _action(row["action"], row.get("applied_change")), digest(row)),
            )

    def predecessor(self, origin):
        """Return the original change and the version that actually preceded its adoption."""
        return self.state.db.execute(
            """SELECT method, suffix, plan, a.version AS previous FROM trial_effect
               JOIN trial_verdict v USING(activation) JOIN activation a ON a.id=v.parent
               WHERE v.activation=? AND decision='eligible'""", (origin,),
        ).fetchone()

    def _consumption(self, expected, plan, rows):
        """Credit work only after the parent's change was exercised on fresh field input."""
        use = plan.get("use")
        if not use:
            return
        effect = self.predecessor(expected["origin"])
        if (not effect or use.get("activation") != expected["id"] or use.get("plan") != effect["plan"]
                or use.get("previous") != effect["previous"]
                or not use.get("selected") or not use.get("patch") or not use.get("diagnosis")
                or use.get("prerequisites") != ["channel." + effect["method"] + effect["suffix"]]):
            return
        for key in plan["guards"]:
            row = rows["parent"].get(key)
            if (plan["guard_suffixes"].get(key) != effect["suffix"] or not row
                    or use.get("before", {}).get(key) != "direct"
                    or row["channel"] != effect["method"] or not row["advice_calls"]
                    or row.get("qualified") is not True or facts(row)["Z"] is not True
                    or dispatch_evidence(row, must_report=True) != ("cc-haha", plan["model"])):
                continue
            changed = self.state.db.execute(
                """UPDATE trial_use SET role='development'
                   WHERE activation=? AND receipt=? AND role='continuation' AND action=?""",
                (expected["id"], plan["development"], _development(use)),
            ).rowcount
            if changed:
                return dict(**use, guard=key, input_sha=row["input_sha"], receipt=row["receipt"],
                            development=plan["development"], calls=row["advice_calls"])

    def decide(self, expected, version, plan, rows, proofs):
        """Recompute the original decision under the owner fence, never trust a candidate verdict."""
        with self.state.transaction():
            self.guard(expected, healthy=True)
            self.check_available(version)
            parent = versions.verify(self.state.root, expected["version"])
            child = versions.verify(self.state.root, version)
            if (
                "isolated-adoption" not in self.state.config["authority"]
                or digest({k: v for k, v in plan.items() if k != "sha"}) != plan["sha"]
                or plan["commission"] != self.state.config["commission"]
                or plan["parent"] != parent["engine_sha"] or plan["candidate"] != child["engine_sha"]
                or parent["engine_sha"] == child["engine_sha"]
                or plan["route_sha"] != parent["route_sha"] or child["route_sha"] != parent["route_sha"]
                or parent["adapter_sha"] != child["adapter_sha"]
                or plan["kind"] != "correctness" or plan.get("must_report") is not True
                or not plan.get("suffix") or set(plan.get("guard_suffixes", {})) != set(plan["guards"])
                or plan.get("shared") is not False or not proofs.get("scope") or plan.get("scope") != proofs["scope"]
                or not self.state.db.execute(
                    "SELECT 1 FROM trial_use WHERE activation=? AND receipt=? "
                    "AND role IN ('baseline','continuation')",
                    (expected["id"], plan.get("development")),
                ).fetchone()
            ):
                raise ValueError("unapproved version or scope")
            if self.state.db.execute("SELECT 1 FROM trial_verdict WHERE plan=?", (plan["sha"],)).fetchone():
                raise ValueError("consumed plan")
            if set(rows) != {"parent", "candidate"} or plan.get("trial_route") != self.state.config["route"]:
                raise ValueError("unapproved comparison")
            for label, side in rows.items():
                package = parent if label == "parent" else child
                for key, row in side.items():
                    if (
                        key not in plan["inputs"] or row["input_sha"] != plan["inputs"][key]
                        or row["package_sha"] != package["package_sha"]["cc-haha"]
                        or row["adapter_sha"] != package["adapter_sha"]["cc-haha"]
                        or row["trial_route"] != self.state.config["route"]
                        or row.get("session") != row["native_receipt"]["session"]
                        or row.get("host") != "cc-haha"
                        or row.get("requested_model") != plan["model"]
                        or row.get("resolved_model") != plan["model"]
                    ):
                        raise ValueError("unbound comparison")
                    self.state.db.execute("INSERT INTO trial_comparison VALUES (?,?,?,?,?)",
                                          (plan["sha"], *self._fresh(row)))
            result = improve.compare(plan, rows, proofs)
            used = self._consumption(expected, plan, rows)
            if used:
                result["consumption"] = used
            activation = None
            if result["decision"] == "eligible":
                if not all(r.get("qualified") is True and facts(r)["Z"] is True for r in rows["candidate"].values()):
                    raise ValueError("unqualified candidate")
                adopted = self.state.db.execute(
                    "SELECT 1 FROM trial_verdict WHERE activation=?",
                    (expected["origin"],),
                ).fetchone()
                if adopted and not used:
                    result["hold"] = "no verified contribution to subsequent development"
                else:
                    activation = self._switch(version, expected["id"], result["evaluation_sha"])
                    self.state.db.execute("INSERT INTO trial_effect VALUES (?,?,?)",
                                          (activation, plan["method"], plan["suffix"]))
            self.state.db.execute("INSERT INTO trial_verdict VALUES (?,?,?,?,?,?)",
                                  (plan["sha"], expected["id"], version, result["decision"],
                                   activation, digest([plan, rows, proofs])))
            outcome = dict(result, activation=activation, plan=plan["sha"])
            self.state.record("trial-decision", outcome)
            return outcome

    def check_available(self, version):
        if self.state.db.execute("SELECT 1 FROM trial_withdrawal WHERE version=?", (version,)).fetchone():
            raise ValueError("withdrawn version cannot re-enter this trial")

    def rollback(self, expected, evidence):
        """Restore the closest previously confirmed ancestor, never a proposed path."""
        with self.state.transaction():
            self.guard(expected)
            if "rollback" not in self.state.config["authority"] or not evidence:
                raise ValueError("unauthorized rollback")
            cursor = self.current()
            self.state.db.execute("INSERT INTO trial_withdrawal VALUES (?,?,?)",
                                  (cursor["version"], cursor["id"], digest(evidence)))
            while cursor and cursor["parent"]:
                cursor = self.state.db.execute("SELECT * FROM activation WHERE id=?", (cursor["parent"],)).fetchone()
                if (cursor and cursor["healthy"] and not self.state.db.execute(
                        "SELECT 1 FROM trial_withdrawal WHERE version=?", (cursor["version"],)).fetchone()):
                    return self._switch(cursor["version"], expected["id"], digest(evidence), restore=True)
            raise ValueError("no healthy ancestor")

    def report(self):
        return snapshot(self.state.db)


def current_pointer(db):
    current = db.execute("SELECT * FROM activation ORDER BY id DESC LIMIT 1").fetchone()
    if not current:
        return None
    # Restoration records point to the healthy activation they reloaded.
    # Its obligations survive, its receipts cannot be used a second time.
    origin = current
    while origin["parent"]:
        previous = db.execute("SELECT * FROM activation WHERE id=?", (origin["parent"],)).fetchone()
        if not previous or previous["id"] >= origin["id"]:
            raise ValueError("invalid parent lineage")
        if previous["version"] != current["version"]:
            break
        origin = previous
    control = db.execute("SELECT * FROM campaign").fetchone()
    return dict(id=current["id"], origin=origin["id"], version=current["version"], healthy=bool(current["healthy"]),
                revision=control["revision"], epoch=control["epoch"])


def contributions(db):
    """Old roles survive as evidence but cannot mint a use without the original binding."""
    for detail, in db.execute("SELECT detail FROM event WHERE kind='trial-decision' ORDER BY seq"):
        result = json.loads(detail)
        use = result.get("consumption")
        if not use:
            continue
        matched = db.execute(
            """SELECT a.version FROM trial_use u JOIN activation a ON a.id=u.activation
               JOIN trial_verdict v ON v.parent=a.id JOIN trial_comparison c ON c.plan=v.plan
               WHERE u.role='development' AND u.activation=? AND u.receipt=? AND u.action=?
                 AND v.plan=? AND c.receipt=?""",
            (use["activation"], use["development"], _development(use), result["plan"], use["receipt"]),
        ).fetchone()
        if matched:
            yield dict(version=matched["version"], evaluation=result["plan"], **use)


def snapshot(db):
    """Read the same activation history on a live connection or a read-only audit."""
    credited = list(contributions(db))
    healthy = db.execute(
        """SELECT id,version FROM activation WHERE healthy=1
           AND version NOT IN (SELECT version FROM trial_withdrawal) ORDER BY id DESC LIMIT 1"""
    ).fetchone()
    return dict(
        current=current_pointer(db), last_healthy=dict(healthy) if healthy else None, contributions=credited,
        self_uses=len({c["version"] for c in credited}),
        versions=[dict(r) for r in db.execute("SELECT * FROM activation ORDER BY id")],
        decisions=[dict(r) for r in db.execute("SELECT * FROM trial_verdict ORDER BY rowid")],
        uses=[dict(r) for r in db.execute("SELECT * FROM trial_use ORDER BY rowid")],
        rollbacks=[json.loads(r["detail"]) for r in db.execute(
            "SELECT detail FROM event WHERE kind='rollback' ORDER BY seq")],
    )
