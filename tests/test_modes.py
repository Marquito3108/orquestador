import subprocess

import pytest
from conftest import plan, writer

from orquestador import paths
from orquestador.errors import OrqError
from orquestador.graph import autopilot, continue_full, resume, start


def approve(res, by="persona"):
    return {"decision": "approve", "hash": res["gate"]["hash"][:8], "by": by}


def branch_files(repo, task_id):
    return subprocess.run(["git", "ls-tree", "-r", "--name-only", f"orq/{task_id}"], cwd=repo, capture_output=True,
                          text=True).stdout.split()


# ---------------------------------------------------------------- verify

def test_verify_only_analyzes_and_proposes(ctx_factory, repo):
    ctx = ctx_factory({"planner": plan(questions=["¿Qué base de datos?"],
                                       followups=[{"title": "Agregar caché", "requirement": "r", "needs_decision": False}],
                                       adr={"needed": True, "title": "Usar Redis", "context": "c", "decision": "d",
                                            "consequences": "La caché queda detrás de un puerto."})})
    ctx.db.create_task("V1", "demo", "Analizar", "req", "verify")
    res = start(ctx, "V1")
    assert res["status"] == "done" and res["gate"] is None
    assert [c.role for c in ctx.runner.calls] == ["explorer", "planner", "po", "po"]  # el PO ve el ADR y el seguimiento
    assert not (repo / "nuevo.py").exists()
    items = ctx.db.backlog("demo")
    assert sorted(r["kind"] for r in items) == ["decision", "followup"]  # verify propone; no lanza tareas
    [decision] = [r for r in items if r["kind"] == "decision"]
    assert decision["title"].startswith("ADR propuesto (verify): Usar Redis")
    assert ctx.db.pending("demo") == []
    assert not (repo / "docs" / "adr").exists()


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


def test_security_major_finding_retries_like_the_reviewer(ctx_factory):
    ctx = ctx_factory({"planner": plan(), "implementer": writer(),
                       "security": {"approved": False, "summary": "falta autorización",
                                    "findings": [{"severity": "major", "file": "nuevo.py",
                                                  "message": "el RPC no comprueba el rol"}]}})
    ctx.db.create_task("S4", "demo", "t", "req", "supervised")
    res = resume(ctx, "S4", approve(start(ctx, "S4")))
    assert res["gate"]["gate"] == "HUMAN" and "no comprueba el rol" in res["gate"]["feedback"]
    assert "security" in [c.role for c in ctx.runner.calls]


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
                                       followups=[{"title": "Hacer B", "requirement": "rb", "needs_decision": False,
                                                   "files": ["otro.py"]},
                                                  {"title": "Elegir proveedor", "requirement": "rp", "needs_decision": True}],
                                       adr={"needed": True, "title": "ADR 0001: Usar ISO", "context": "c", "decision": "d",
                                            "consequences": "Las fechas salen en ISO 8601."}),
                       "implementer": writer()})
    ctx.db.create_task("F1", "demo", "Hacer A", "req", "full")
    res = start(ctx, "F1")
    assert res["status"] == "done" and res["gate"] is None
    kinds = sorted(r["kind"] for r in ctx.db.backlog("demo"))
    assert kinds == ["decision", "followup", "question"]
    child = res["values"]["spawned"]
    assert len(child) == 1 and ctx.db.task(child[0])["parent"] == "F1" and ctx.db.task(child[0])["mode"] == "full"
    assert ctx.db.task(child[0])["requirement"] == "rb\n\nTarea padre F1: Hacer A\n\nreq"
    [adr] = [f for f in branch_files(repo, "F1") if f.startswith("docs/adr/")]  # el ADR se crea una sola vez
    assert adr.startswith("docs/adr/0001-usar-iso")
    body = subprocess.run(["git", "show", f"orq/F1:{adr}"], cwd=repo, capture_output=True, text=True).stdout
    assert "# 0001. Usar ISO" in body and "Las fechas salen en ISO 8601." in body
    assert len([r for r in ctx.db.backlog("demo")
                if r["kind"] == "decision" and r["title"].startswith("Revisar ADR 0001")]) == 1
    assert "nuevo.py" in branch_files(repo, "F1")


def test_full_drops_followups_that_are_not_executable(ctx_factory):
    ctx = ctx_factory({"planner": plan(followups=[
        {"title": "Real", "requirement": "hacer otro", "needs_decision": False, "files": ["otro.py"]},
        {"title": "Stack de la spec", "requirement": "definir stack", "needs_decision": False},
        {"title": "Borrar los stubs", "requirement": "ya no sirven", "needs_decision": False, "files": ["stub.py"]},
        {"title": "Validar envoy", "requirement": "cuando exista el pipeline", "needs_decision": False,
         "files": ["ci.yml"]},
        {"title": "Persistencia", "requirement": "guardar", "needs_decision": False, "files": ["p.py"]},
        {"title": "Ya escrita", "requirement": "el archivo", "needs_decision": False, "files": ["nuevo.py"]},
        {"title": "Premisa falsa", "requirement": "REQ-151 no es ese campo", "needs_decision": False,
         "files": ["z.py"]},
    ]), "implementer": writer(), "po": _po_followups})
    ctx.db.create_task("YA", "demo", "Persistencia", "ya", "full")
    ctx.db.create_task("F7", "demo", "Padre", "req", "full")
    res = start(ctx, "F7")
    assert res["status"] == "done"
    assert [c["title"] for c in ctx.db.children("F7")] == ["Real"]
    open_titles = [r["title"] for r in ctx.db.backlog("demo")]
    assert "Stack de la spec" in open_titles and "Validar envoy" in open_titles
    discarded = [e["detail"] for e in ctx.db.events("F7") if e["detail"].startswith("DERIVADA descartada")]
    assert any("Borrar los stubs" in d for d in discarded)
    assert any("Persistencia" in d and "YA" in d for d in discarded)
    assert any("Ya escrita" in d for d in discarded)
    assert any("Premisa falsa" in d and "sin_respaldo" in d for d in discarded)
    assert any("Persistencia" in c.prompt for c in ctx.runner.calls if c.role == "planner")


def _po_followups(call):
    if "Seguimiento que se volvería una tarea" in call.prompt and "Premisa falsa" in call.prompt:
        return {"verdict": "sin_respaldo", "title": "", "detail": "", "reason": "la premisa no se sostiene"}
    return {"verdict": "vigente", "title": "", "detail": "", "reason": "trabajo concreto"}


def test_remove_happens_in_the_same_task(ctx_factory, repo):
    ctx = ctx_factory({"planner": plan(remove=["app.py"]), "implementer": writer()})
    ctx.db.create_task("F8", "demo", "t", "req", "full")
    assert start(ctx, "F8")["status"] == "done"
    names = branch_files(repo, "F8")
    assert "nuevo.py" in names and "app.py" not in names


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


def test_deferred_run_reopens_the_same_worktree(ctx_factory, repo):
    reviews = {"n": 0}

    def review(call):
        reviews["n"] += 1
        if reviews["n"] <= 2:
            return {"approved": False, "summary": "no", "findings": []}
        return {"approved": True, "summary": "ok", "findings": []}

    ctx = ctx_factory({"planner": plan(), "implementer": writer(), "reviewer": review})
    ctx.db.create_task("F4", "demo", "t", "req", "full")
    res = start(ctx, "F4")
    assert res["status"] == "deferred"
    assert "nuevo.py" not in branch_files(repo, "F4")
    with pytest.raises(OrqError, match="orq run F4"):
        resume(ctx, "F4", {"decision": "approve", "hash": "abcd1234"})
    res = start(ctx, "F4")
    assert res["status"] == "done" and reviews["n"] == 3
    assert "nuevo.py" in branch_files(repo, "F4")
    titles = [r["title"] for r in ctx.db.backlog("demo")]
    assert any(t.startswith("Reapertura de F4") for t in titles)


def test_deferred_without_worktree_is_not_reopened(ctx_factory, repo):
    ctx = ctx_factory({"planner": plan(), "implementer": writer(),
                       "reviewer": {"approved": False, "summary": "no", "findings": []}})
    ctx.db.create_task("F6", "demo", "t", "req", "full")
    assert start(ctx, "F6")["status"] == "deferred"
    subprocess.run(["git", "worktree", "remove", "--force", str(paths.worktrees_dir("demo") / "F6")],
                   cwd=repo, check=True)
    with pytest.raises(OrqError, match="worktree ya no está"):
        start(ctx, "F6")
    assert ctx.db.task("F6")["status"] == "deferred"


def test_full_chat_continues_and_the_reason_goes_to_the_backlog(ctx_factory, repo):
    ctx = ctx_factory({"planner": plan(risk="high"), "implementer": writer()})
    ctx.db.create_task("F5", "demo", "t", "req", "full")
    res = start(ctx, "F5")
    assert res["status"] == "waiting_gate"
    res = continue_full(ctx, "F5", {"hash": res["gate"]["hash"][:8], "reason": "el riesgo alto no toca datos", "by": "chat"})
    assert res["status"] == "done"
    assert "nuevo.py" in branch_files(repo, "F5")
    titles = [r["title"] for r in ctx.db.backlog("demo")]
    assert "plan de riesgo alto" in titles and "el riesgo alto no toca datos" in titles


def test_failed_agent_retries_the_same_step_and_keeps_the_worktree(ctx_factory, repo):
    seen = {"n": 0}

    def impl(call):
        seen["n"] += 1
        if seen["n"] == 1:
            (call.cwd / "parcial.py").write_text("x = 1\n", encoding="utf-8")
            raise OrqError("implementer: el agente superó 1200s")
        assert (call.cwd / "parcial.py").read_text(encoding="utf-8") == "x = 1\n"
        writer()(call)
        return {"summary": "ok", "files": ["nuevo.py"]}

    ctx = ctx_factory({"planner": plan(), "implementer": impl})
    ctx.db.create_task("TO", "demo", "t", "req", "full")
    with pytest.raises(OrqError, match="superó"):
        start(ctx, "TO")
    assert ctx.db.task("TO")["status"] == "failed"
    res = start(ctx, "TO")
    assert res["status"] == "done" and seen["n"] == 2
    assert any("Reintento tras fallo" in r["title"] for r in ctx.db.backlog("demo"))
    assert "parcial.py" in branch_files(repo, "TO") and "nuevo.py" in branch_files(repo, "TO")


def test_unexpected_crash_marks_failed_and_run_retries(ctx_factory, repo):
    # A bug inside a node (not an OrqError) used to leave the task in `running`, and `orq run` refused it.
    seen = {"n": 0}

    def impl(call):
        seen["n"] += 1
        if seen["n"] == 1:
            raise AttributeError("'NoneType' object has no attribute 'strip'")
        writer()(call)
        return {"summary": "ok", "files": ["nuevo.py"]}

    ctx = ctx_factory({"planner": plan(), "implementer": impl})
    ctx.db.create_task("TC", "demo", "t", "req", "full")
    with pytest.raises(AttributeError):
        start(ctx, "TC")
    row = ctx.db.task("TC")
    assert row["status"] == "failed" and "AttributeError" in row["detail"]
    assert start(ctx, "TC")["status"] == "done" and seen["n"] == 2


def test_run_reports_each_agent_as_it_starts(ctx_factory):
    seen = []
    ctx = ctx_factory({"planner": plan()})
    ctx.progress = lambda tid, msg: seen.append(msg)
    ctx.db.create_task("TO", "demo", "t", "req", "verify")
    start(ctx, "TO")
    assert any(m.startswith("explorer empieza") for m in seen)
    assert any(m.startswith("planner empieza") for m in seen)
    assert any("terminó" in m for m in seen)


def test_cancel_stops_the_task_and_run_does_not_resume_it(ctx_factory):
    ctx = ctx_factory()
    ctx.db.create_task("TO", "demo", "t", "req", "full")
    ctx.db.set_status("TO", "failed", "implementer: el agente superó 1200s")
    ctx.db.cancel("TO", "ya no se reintenta")
    row = ctx.db.task("TO")
    assert row["status"] == "aborted" and row["detail"] == "ya no se reintenta" and row["pending_gate"] is None
    with pytest.raises(OrqError, match="aborted"):
        start(ctx, "TO")
    with pytest.raises(OrqError, match="ya está"):
        ctx.db.cancel("TO", "otra vez")


def test_continue_is_refused_outside_full(ctx_factory):
    ctx = ctx_factory({"planner": plan()})
    ctx.db.create_task("F6", "demo", "t", "req", "supervised")
    res = start(ctx, "F6")
    with pytest.raises(OrqError, match="solo existe en modo full"):
        continue_full(ctx, "F6", {"hash": res["gate"]["hash"][:8], "reason": "sigo", "by": "chat"})
    assert ctx.db.task("F6")["status"] == "waiting_gate" and ctx.db.backlog("demo") == []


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
            return plan(followups=[{"title": "Siguiente", "requirement": "r2", "needs_decision": False,
                                    "files": ["siguiente.py"]}])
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
    child = ctx.db.children("A1")[0]
    assert child["status"] == "done" and child["title"] == "Siguiente"
    assert child["requirement"] == "r2\n\nTarea padre A1: Primera\n\nr1"
    signals = ctx.db.signals("demo")
    assert any(s["detail"].startswith(f"DERIVADA {child['id']} en curso") and "Padre A1" in s["detail"] for s in signals)
    assert any(s["detail"] == f"DERIVADA {child['id']} done: {child['title']}. Padre A1." for s in signals)
