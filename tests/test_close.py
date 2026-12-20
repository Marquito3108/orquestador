"""El cierre fusiona a la base solo cuando el perfil lo pide y el cierre quedó aprobado."""
import subprocess

import pytest
from conftest import git, plan, writer

from orquestador.errors import OrqError
from orquestador.graph import resume, start
from orquestador.profile import Workspace


def approve(res, accept_adr=None):
    decision = {"decision": "approve", "hash": res["gate"]["hash"][:8], "by": "persona"}
    if accept_adr:
        decision["accept_adr"] = accept_adr
    return decision


def merge_ws():
    return Workspace(isolation="worktree", base_branch="main", merge_on_close=True)


def main_has(repo, name):
    listed = subprocess.run(["git", "ls-tree", "-r", "--name-only", "main"], cwd=repo, capture_output=True, text=True)
    return name in listed.stdout.split()


def test_close_without_the_flag_leaves_main_untouched(ctx_factory, repo):
    ctx = ctx_factory({"planner": plan(), "implementer": writer()})
    ctx.db.create_task("C0", "demo", "t", "req", "supervised")
    res = resume(ctx, "C0", approve(start(ctx, "C0")))
    assert res["gate"]["gate"] == "CIERRE" and not res["gate"].get("merge")
    res = resume(ctx, "C0", approve(res))
    assert res["status"] == "done"
    assert not main_has(repo, "nuevo.py")


def test_approved_close_merges_with_no_ff(ctx_factory, repo):
    ctx = ctx_factory({"planner": plan(), "implementer": writer()}, workspace=merge_ws())
    ctx.db.create_task("C1", "demo", "Cerrar", "req", "supervised")
    res = resume(ctx, "C1", approve(start(ctx, "C1")))
    assert res["gate"]["merge"] is True
    assert not main_has(repo, "nuevo.py")
    res = resume(ctx, "C1", approve(res))
    assert res["status"] == "done" and "fusionado" in res["values"]["detail"]
    assert main_has(repo, "nuevo.py")
    parents = git(repo, "rev-list", "--parents", "-n", "1", "main").split()
    assert len(parents) == 3


def test_rejected_close_does_not_merge(ctx_factory, repo):
    ctx = ctx_factory({"planner": plan(), "implementer": writer()}, workspace=merge_ws())
    ctx.db.create_task("C2", "demo", "t", "req", "supervised")
    res = resume(ctx, "C2", approve(start(ctx, "C2")))
    res = resume(ctx, "C2", {"decision": "reject", "hash": "", "by": "persona", "reason": "no"})
    assert res["status"] == "rejected"
    assert not main_has(repo, "nuevo.py")


def test_close_accepts_only_the_named_project_adr(ctx_factory, repo):
    adr = "docs/adr/0046-parametros.md"

    def impl(call):
        path = call.cwd / "docs" / "adr" / "0046-parametros.md"
        path.parent.mkdir(parents=True)
        path.write_text("# ADR 0046\n\nEstado: propuesto\n", encoding="utf-8")
        return {"summary": "adr", "files": [adr]}

    ctx = ctx_factory({"planner": plan(files=[adr]), "implementer": impl}, workspace=merge_ws())
    ctx.db.create_task("C3", "demo", "t", "req", "supervised")
    res = resume(ctx, "C3", approve(start(ctx, "C3")))
    assert res["gate"]["adrs"] == [adr]
    with pytest.raises(OrqError, match="no dejó pendiente"):
        resume(ctx, "C3", approve(res, ["docs/adr/otro.md"]))
    assert ctx.db.task("C3")["status"] == "waiting_gate"
    res = resume(ctx, "C3", approve(res, [adr]))
    assert res["status"] == "done"
    text = git(repo, "show", f"main:{adr}")
    assert "Estado: aceptado" in text


def test_full_low_risk_merges_and_medium_waits_for_close(ctx_factory, repo):
    low = ctx_factory({"planner": plan(risk="low"), "implementer": writer()}, workspace=merge_ws())
    low.db.create_task("C4", "demo", "t", "req", "full")
    res = start(low, "C4")
    assert res["status"] == "done" and main_has(repo, "nuevo.py")

    medium = ctx_factory({"planner": plan(risk="medium"), "implementer": writer("otro.py")}, workspace=merge_ws())
    medium.db.create_task("C5", "demo", "t", "req", "full")
    res = start(medium, "C5")
    assert res["status"] == "waiting_gate" and res["gate"]["gate"] == "CIERRE"
    assert not main_has(repo, "otro.py")
    res = resume(medium, "C5", approve(res))
    assert res["status"] == "done" and main_has(repo, "otro.py")


def test_merge_conflict_leaves_main_and_the_task_branch(ctx_factory, repo):
    ctx = ctx_factory({"planner": plan(), "implementer": writer()}, workspace=merge_ws())
    ctx.db.create_task("C6", "demo", "t", "req", "supervised")
    res = resume(ctx, "C6", approve(start(ctx, "C6")))
    (repo / "nuevo.py").write_text("en main\n", encoding="utf-8")
    git(repo, "add", "nuevo.py")
    git(repo, "commit", "-q", "-m", "otro cambio")
    with pytest.raises(OrqError, match="merge"):
        resume(ctx, "C6", approve(res))
    assert ctx.db.task("C6")["status"] == "failed"
    assert (repo / "nuevo.py").read_text(encoding="utf-8") == "en main\n"
    assert "orq/C6" in git(repo, "branch", "--list", "orq/C6")
