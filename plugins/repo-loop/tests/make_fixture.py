#!/usr/bin/env python3
"""Rebuild tests/fixtures/lane_snapshot.json from a live control-plane read, sanitized for this PUBLIC repo.

Keeps structure, statuses, kinds, timestamps, counts and the dependency graph; replaces every id, title, lane,
repo, worker and free-text value with a placeholder. Run on a host with a control plane, then review the diff:

    python plugins/repo-loop/tests/make_fixture.py <lane>
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
KEEP = {"status", "block_kind", "kind", "state", "clear_authority", "ask_kind", "interaction", "bin", "host_type",
        "readiness", "workspace_kind", "model_tier", "reasoning_effort", "available_actions", "choice_action",
        "source", "tier", "role", "policy", "source_kind", "red"}
TS = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.+-]+Z?$")
SAFE = re.compile(r"^[a-z0-9_:.-]{1,40}$")
ID_KEYS = {"id", "card_id", "dependent_id", "prereq_id", "parent_id", "child_id", "target_card_id",
           "current_run_id", "ask_id", "worker_session_id", "owning_session_id", "session_id", "lease_owner",
           "worker_id", "instance_id", "peek_session_id", "project_id", "idempotency_key", "branch_name"}
LANE_KEYS = {"lane", "name", "dependent_lane", "prereq_lane"}


class Scrub:
    def __init__(self, lane: str):
        self.ids: dict[str, str] = {}
        self.lanes = {lane: "alpha"}
        self.titles = 0

    def ident(self, v: str) -> str:
        if v not in self.ids:
            prefix = v.split("_", 1)[0] if "_" in v and len(v.split("_", 1)[0]) <= 10 else "id"
            self.ids[v] = f"{prefix}_{len(self.ids) + 1:04d}"
        return self.ids[v]

    def lane(self, v: str) -> str:
        if v not in self.lanes:
            self.lanes[v] = ["beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta"][len(self.lanes) - 1]
        return self.lanes[v]

    def walk(self, obj, key=None):
        if isinstance(obj, dict):
            # Dict keys can be data too (e.g. per-worker maps): keep identifier-like keys only.
            return {(k if SAFE.match(k) else self.ident(k)): self.walk(v, k) for k, v in obj.items()}
        if isinstance(obj, list):
            if key in ("capabilities", "required_capabilities", "skills", "labels"):
                return [f"cap-{i}" for i, _ in enumerate(obj)]
            return [self.walk(v, key) for v in obj]
        if key in ("pr_number", "gh_run_id") and isinstance(obj, int):
            return 100 + int(self.ident(str(obj)).rsplit("_", 1)[1])
        if not isinstance(obj, str):
            return obj
        if (key in KEEP and SAFE.match(obj)) or TS.match(obj):
            return obj
        if key in ID_KEYS:
            return self.ident(obj)
        if key in LANE_KEYS:
            return self.lane(obj)
        if key in ("title", "prereq_title", "session_title"):
            self.titles += 1
            return f"Card title {self.titles}"
        if key in ("repo",):
            return "example/repo"
        if key in ("target",):
            return "example/repo#1"
        if key in ("git_sha", "commit_sha"):
            return "0" * 40
        return "redacted"


def main(lane: str) -> None:
    sys.path.insert(0, str(HERE.parent / "dashboard"))
    import plugin_api as api  # noqa: E402

    get = api.getter()
    if get is None:
        raise SystemExit("control plane not configured")
    raw = api._sub("service").collect(get, lane)
    raw["lane"] = dict(raw["lane"])
    out = Scrub(lane).walk(raw)
    path = HERE / "fixtures" / "lane_snapshot.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(out, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")
    print(path, len(out["cards"]), "cards")


if __name__ == "__main__":
    main(sys.argv[1])
