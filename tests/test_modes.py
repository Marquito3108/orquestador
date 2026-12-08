import subprocess

import pytest
from conftest import plan, writer

from orquestador.adr import AdrStore
from orquestador.errors import OrqError
from orquestador.graph import autopilot, resume, start


def approve(res, by="persona"):
    return {"decision": "approve", "hash": res["gate"]["hash"][:8], "by": by}


def branch_files(repo, task_id):
    return subprocess.run(["git", "ls-tree", "-r", "--name-only", f"orq/{task_id}"], cwd=repo, capture_output=True,
                          text=True).stdout.split()


# ---------------------------------------------------------------- verify

def test_verify_only_analyzes_and_proposes(ctx_factory, repo):
    ctx = ctx_factory({"planner": plan(questions=["¿Qué base de datos?"],
                                       followups=[{"title": "Agregar caché", "requirement": "r", "needs_decision": False}],
                                       adr={"needed": True, "title": "Usar Redis", "context": "c", "decision": "d"})})
    ctx.db.create_task("V1", "demo", "Analizar", "req", "verify")
    res = start(ctx, "V1")
    assert res["status"] == "done" and res["gate"] is None
    assert [c.role for c in ctx.runner.calls] == ["planner"]
    assert not (repo / "nuevo.py").exists()
    assert [r["kind"] for r in ctx.db.backlog("demo")] == ["followup"]  # verify propone; no lanza tareas
    assert ctx.db.pending("demo") == []
    assert [a.title for a in AdrStore.for_project("demo").list()] == ["Usar Redis"]


# ---------------------------------------------------------------- supervised

def test_supervised_waits_for_human_at_every_gate(ctx_factory, repo):
    ctx = ctx_factory({"planner": plan(), "implementer": writer()})
    ctx.db.create_task("S1", "demo", "Crear archivo", "req", "supervised")
    res = start(ctx, "S1")
    assert res["status"] == "waiting_gate" and res["gate"]["gate"] == "PLAN"  # aun con riesgo bajo: nunca auto
    res = resume(ctx, "S1", approve(res))
    assert res["status"] == "waiting_gate" and res["gate"]["gate"] == "CIERRE"
    assert res["gate"]["changed"] == ["nuevo.py"]
    res = resume(ctx, "S1", approve(res))
    assert res["status"] == "done"
    assert "nuevo.py" in branch_files(repo, "S1")
    assert not (repo / "nuevo.py").exists()  # el checkout del usuario no se toca


def test_supervised_stale_hash_is_refused_and_gate_stays(ctx_factory):
    ctx = ctx_factory({"planner": plan(), "implementer": writer()})
    ctx.db.create_task("S2", "demo", "t", "req", "supervised")
    res = start(ctx, "S2")
    with pytest.raises(OrqError, match="no es el del GATE-PLAN"):
        resume(ctx, "S2", {"decision": "approve", "hash": "deadbeef", "by": "p"})
    assert ctx.db.task("S2")["status"] == "waiting_gate"
    assert resume(ctx, "S2", approve(res))["gate"]["gate"] == "CIERRE"


def test_supervised_exhausted_retries_go_to_human(ctx_factory):
    ctx = ctx_factory({"planner": plan(), "implementer": writer(),
                       "reviewer": {"approved": False, "summary": "mal",
                                    "findings": [{"severity": "major", "file": "nuevo.py", "message": "falta x"}]}})
    ctx.db.create_task("S3", "demo", "t", "req", "supervised")
    res = resume(ctx, "S3", approve(start(ctx, "S3")))
    assert res["gate"]["gate"] == "HUMAN" and "falta x" in res["gate"]["feedback"]
    assert ctx.db.backlog("demo") == []


# ---------------------------------------------------------------- full

def test_full_self_approves_and_sends_decisions_to_backlog(ctx_factory, repo):
    ctx = ctx_factory({"planner": plan(risk="medium", files=["a.py", "b.py", "c.py", "d.py"],
                                       questions=["¿Formato de fechas?"], assumptions=["ISO 8601"],
                                       followups=[{"title": "Hacer B", "requirement": "rb", "needs_decision": False},
                                                  {"title": "Elegir proveedor", "requirement": "rp", "needs_decision": True}],
                                       adr={"needed": True, "title": "Usar ISO", "context": "c", "decision": "d"}),
                       "implementer": writer()})
    ctx.db.create_task("F1", "demo", "Hacer A", "req", "full")
    res = start(ctx, "F1")
    assert res["status"] == "done" and res["gate"] is None
    kinds = sorted(r["kind"] for r in ctx.db.backlog("demo"))
    assert kinds == ["decision", "followup", "question"]
    child = res["values"]["spawned"]
    assert len(child) == 1 and ctx.db.task(child[0])["parent"] == "F1" and ctx.db.task(child[0])["mode"] == "full"
    assert len(AdrStore.for_project("demo").list()) == 1  # el ADR se crea una sola vez
    assert "nuevo.py" in branch_files(repo, "F1")


def test_full_stops_only_on_critical(ctx_factory):
    ctx = ctx_factory({"planner": plan(risk="high")})
    ctx.db.create_task("F2", "demo", "t", "req", "full")
    res = start(ctx, "F2")
    assert res["status"] == "waiting_gate" and res["gate"]["critical"] == ["plan de riesgo alto"]
    assert [r["kind"] for r in ctx.db.backlog("demo")] == ["critical"]


def test_full_defers_instead_of_stopping(ctx_factory):
    ctx = ctx_factory({"planner": plan(), "implementer": writer(),
                       "reviewer": {"approved": False, "summary": "no", "findings": []}})
    ctx.db.create_task("F3", "demo", "t", "req", "full")
    res = start(ctx, "F3")
    assert res["status"] == "deferred" and res["gate"] is None
    assert [r["kind"] for r in ctx.db.backlog("demo")] == ["deferred"]


def test_full_permission_violation_is_critical(ctx_factory):
    ctx = ctx_factory({"planner": plan(), "implementer": writer(".env", "TOKEN=1")})
    ctx.db.create_task("F4", "demo", "t", "req", "full")
    res = start(ctx, "F4")
    assert res["gate"]["gate"] == "HUMAN" and res["gate"]["violations"] == [".env: ruta secreta"]
    assert [r["kind"] for r in ctx.db.backlog("demo")] == ["critical"]


def test_autopilot_runs_spawned_tasks_and_skips_critical(ctx_factory):
    calls = {"n": 0}

    def planner(call):
        calls["n"] += 1
        if calls["n"] == 1:
            return plan(followups=[{"title": "Siguiente", "requirement": "r2", "needs_decision": False}])
        if calls["n"] == 2:
            return plan(risk="high")
        return plan(files=["otro.py"])

    ctx = ctx_factory({"planner": planner, "implementer": writer()})
    ctx.db.create_task("A1", "demo", "Primera", "r1", "full")
    ctx.db.create_task("A2", "demo", "Segunda", "r2", "full")
    ran = autopilot(ctx)
    statuses = {tid: res["status"] for tid, res in ran}
    assert statuses["A1"] == "done"
    assert statuses["A2"] == "waiting_gate"  # crítica: espera a la persona y el resto sigue
    assert len(ran) == 3 and list(statuses.values()).count("done") == 2
