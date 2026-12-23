"""En full, la fusión automática exige riesgo bajo y «hecho = sí»; si no, espera a una persona (ADR 0034)."""
import subprocess

import pytest
from conftest import plan, writer

from orquestador import trace as tr
from orquestador.errors import OrqError
from orquestador.graph import continue_full, resume, start
from orquestador.profile import Workspace

TRACED = plan(risk="low", traces=[{"id": "REQ-1", "how": "code"}, {"id": "US-9", "how": "out_of_scope",
                                                                     "detail": "otro sprint"}])


def merge_ws():
    return Workspace(isolation="worktree", base_branch="main", merge_on_close=True)


def main_has(repo, name):
    listed = subprocess.run(["git", "ls-tree", "-r", "--name-only", "main"], cwd=repo, capture_output=True, text=True)
    return name in listed.stdout.split()


def reviewer(verdict):
    return {"approved": True, "summary": "ok", "findings": [], "lessons": [],
            "traces": [{"id": "REQ-1", "verdict": verdict, "note": ""}] if verdict else []}


def test_k01_unverified_counts_in_scope_ids_without_verified():
    plan_ = {"traces": [{"id": "REQ-1", "how": "code"}, {"id": "REQ-2", "how": "test"}, {"id": "US-9", "how": "out_of_scope"}]}
    verdicts = {"REQ-1": {"verdict": "verified"}, "REQ-2": {"verdict": "partial"}}
    assert tr.unverified(plan_, verdicts) == ["REQ-2: partial"]
    assert tr.unverified(plan_, {}) == ["REQ-1: sin veredicto", "REQ-2: sin veredicto"]


def test_k02_low_risk_but_unverified_waits_for_a_person(ctx_factory, repo):
    ctx = ctx_factory({"planner": TRACED, "implementer": writer(), "reviewer": reviewer("partial")}, workspace=merge_ws())
    ctx.db.create_task("K2", "demo", "t", "Implementar REQ-1", "full")
    res = start(ctx, "K2")
    assert res["status"] == "waiting_gate" and res["gate"]["gate"] == "CIERRE"
    assert "REQ-1: partial" in res["gate"]["reason"] and "US-9" not in res["gate"]["reason"]
    assert not main_has(repo, "nuevo.py")
    with pytest.raises(OrqError, match="lo aprueba o rechaza una persona"):
        continue_full(ctx, "K2", {"hash": res["gate"]["hash"][:8], "reason": "sigo", "by": "chat"})
    res = resume(ctx, "K2", {"decision": "approve", "hash": res["gate"]["hash"][:8], "by": "persona"})
    assert res["status"] == "done" and main_has(repo, "nuevo.py")


def test_k03_low_risk_and_verified_still_merges_alone(ctx_factory, repo):
    ctx = ctx_factory({"planner": TRACED, "implementer": writer(), "reviewer": reviewer("verified")}, workspace=merge_ws())
    ctx.db.create_task("K3", "demo", "t", "Implementar REQ-1", "full")
    assert start(ctx, "K3")["status"] == "done" and main_has(repo, "nuevo.py")


def test_k04_blocked_work_waits_for_a_person(ctx_factory, repo):
    def impl(call):
        writer()(call)
        return {"summary": "ok", "files": ["nuevo.py"], "verified": [], "blocked": ["falta la migración"]}
    ctx = ctx_factory({"planner": plan(risk="low"), "implementer": impl}, workspace=merge_ws())
    ctx.db.create_task("K4", "demo", "t", "req", "full")
    res = start(ctx, "K4")
    assert res["gate"]["gate"] == "CIERRE" and "falta la migración" in res["gate"]["reason"]
    assert not main_has(repo, "nuevo.py")


def test_k05_without_merge_on_close_full_closes_as_before(ctx_factory, repo):
    ctx = ctx_factory({"planner": TRACED, "implementer": writer(), "reviewer": reviewer("partial")})
    ctx.db.create_task("K5", "demo", "t", "Implementar REQ-1", "full")
    assert start(ctx, "K5")["status"] == "done"  # sin fusión no se toca la base: no hay nada que esperar
