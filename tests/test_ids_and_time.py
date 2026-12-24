"""Ids cortos y distinguibles (ADR 0023) y tiempo por agente y por tarea (ADR 0024)."""
import re
import sys

import pytest
from conftest import plan, writer

from orquestador import cli
from orquestador.errors import AgentTimeout, OrqError
from orquestador.graph import autopilot, roles_for_failure, roles_for_findings, start
from orquestador.profile import Commands, Component, Models, Traceability

PY = f'"{sys.executable}"'


def seq(*outputs):
    calls = []

    def run(call):
        calls.append(call)
        out = outputs[min(len(calls), len(outputs)) - 1]
        return out(call) if callable(out) else out
    run.calls = calls
    return run


def timeout(call):
    raise AgentTimeout(f"{call.role}: el agente superó {call.timeout_s}s")


def count(ctx, role):
    return sum(1 for c in ctx.runner.calls if c.role == role)


# ---------------------------------------------------------------- ids

def test_i01_ids_start_with_what_tells_them_apart(ctx_factory):
    db = ctx_factory().db
    a = db.new_task_id("Crear contraseña")
    b = db.new_task_id("Crear contraseña")
    c = db.new_task_id("   ")
    assert re.fullmatch(r"\d+-crear-contrasena", a) and a != b
    assert int(b.split("-")[0]) == int(a.split("-")[0]) + 1 and c.endswith("-tarea")
    assert len(db.new_task_id("x" * 200)) <= 34


def test_i02_number_is_enough_to_refer_to_a_task(ctx_factory):
    db = ctx_factory().db
    tid = db.new_task_id("Perfil de usuario")
    db.create_task(tid, "demo", "Perfil de usuario", "req", "verify")
    n = tid.split("-")[0]
    assert db.resolve_id(n) == tid and db.resolve_id(tid) == tid
    with pytest.raises(OrqError, match="no existe la tarea 999"):
        db.resolve_id("999")


def test_i03_counter_never_reuses_a_number(ctx_factory):
    db = ctx_factory().db
    db.create_task("1-manual", "demo", "t", "req", "verify")  # alguien usó --id con un número
    assert not db.new_task_id("otra").startswith("1-")


def test_i04_cli_creates_numbered_ids_and_accepts_the_number(ctx_factory, capsys):
    ctx_factory()
    assert cli.main(["--no-tui", "task", "new", "--project", "demo", "--mode", "verify", "--title", "Alta de clientes",
                     "--requirement", "r"]) == 0
    tid = ctx_factory().db.tasks("demo")[-1]["id"]
    assert re.fullmatch(r"\d+-alta-de-clientes", tid)
    assert cli.main(["--no-tui", "task", "status", tid.split("-")[0]]) == 0
    out = capsys.readouterr().out
    assert f"{tid} pending" in out and "título Alta de clientes · tiempo activo 0.0 min" in out


def test_i05_derived_tasks_get_their_own_number_and_keep_the_queue_order(ctx_factory):
    planner = seq(plan(followups=[{"title": "Siguiente paso", "requirement": "r2", "needs_decision": False,
                                   "files": ["siguiente.py"]}]), plan())
    ctx = ctx_factory({"planner": planner, "implementer": writer()})
    ctx.db.create_task("A1", "demo", "Primera", "r1", "full")
    ctx.db.create_task("A2", "demo", "Segunda", "r2", "full")
    ran = [tid for tid, _ in autopilot(ctx)]
    child = ctx.db.children("A1")[0]["id"]
    assert re.fullmatch(r"\d+-siguiente-paso", child)
    assert ran == ["A1", "A2", child]  # la derivada espera su turno aunque su id ordene antes como texto


# ---------------------------------------------------------------- tiempo por agente

def test_t01_agent_cut_by_time_continues_on_what_it_wrote(ctx_factory):
    impl = seq(timeout, writer())
    ctx = ctx_factory({"planner": plan(), "implementer": impl})
    ctx.db.create_task("TO1", "demo", "t", "req", "full")
    assert start(ctx, "TO1")["status"] == "done"
    assert len(impl.calls) == 2
    assert "se cortó por tiempo" not in impl.calls[0].prompt and "no empieces de cero" in impl.calls[1].prompt
    assert any(e["kind"] == "timeout" for e in ctx.db.events("TO1"))


def test_t02_cut_again_fails_the_task_as_before(ctx_factory):
    ctx = ctx_factory({"planner": plan(), "implementer": timeout})
    ctx.db.create_task("TO2", "demo", "t", "req", "full")
    with pytest.raises(AgentTimeout):
        start(ctx, "TO2")
    assert ctx.db.task("TO2")["status"] == "failed" and count(ctx, "implementer") == 2


def test_t03_timeout_per_role(ctx_factory):
    ctx = ctx_factory({"planner": plan(), "implementer": writer()})
    ctx.profile.models = Models(runner="fake", timeout_s=900, timeouts={"reviewer": 300, "implementer": 2400})
    ctx.db.create_task("TO3", "demo", "t", "req", "full")
    start(ctx, "TO3")
    limits = {c.role: c.timeout_s for c in ctx.runner.calls}
    assert limits == {"explorer": 900, "planner": 900, "implementer": 2400, "reviewer": 300,
                      "security": 900}
    with pytest.raises(Exception, match="roles desconocidos"):
        Models(timeouts={"arquitecto": 600})
    with pytest.raises(Exception, match="al menos 60"):
        Models(timeouts={"reviewer": 5})


# ---------------------------------------------------------------- reintentos solo en las zonas implicadas

TWO = ["nuevo.py", "tests/test_nuevo.py"]


def test_t04_missing_citation_only_reruns_the_tester(ctx_factory):
    tester = seq(writer("tests/test_nuevo.py", "x = 1\n"), writer("tests/test_nuevo.py", "# REQ-1\n"))
    ctx = ctx_factory({"planner": plan(files=TWO, traces=[{"id": "REQ-1", "how": "test", "detail": ""}]),
                       "implementer": writer(), "tester": tester})
    ctx.profile.trace = Traceability(prefixes=["REQ"])
    ctx.db.create_task("Z4", "demo", "t", "REQ-1", "full")
    assert start(ctx, "Z4")["status"] == "done"
    assert count(ctx, "implementer") == 1 and count(ctx, "tester") == 2
    assert "implementer: (vuelta anterior)" in tester.calls[1].prompt  # el relevo no se pierde


def test_t05_review_finding_on_a_test_file_only_reruns_its_zone(ctx_factory):
    reviewer = seq({"approved": False, "summary": "no", "traces": [], "lessons": [],
                    "findings": [{"severity": "major", "file": "tests/test_nuevo.py", "message": "no afirma nada"}]},
                   {"approved": True, "summary": "ok", "findings": [], "traces": [], "lessons": []})
    ctx = ctx_factory({"planner": plan(files=TWO), "implementer": writer(),
                       "tester": writer("tests/test_nuevo.py"), "reviewer": reviewer})
    ctx.db.create_task("Z5", "demo", "t", "req", "full")
    assert start(ctx, "Z5")["status"] == "done"
    assert count(ctx, "implementer") == 1 and count(ctx, "tester") == 2


def test_t06_failure_that_names_a_code_file_skips_the_tests(ctx_factory, tmp_path):
    script = tmp_path / "t.py"
    script.write_text("import sys, random\nprint('Error en nuevo.py línea', random.random())\nsys.exit(1)\n",
                      encoding="utf-8")
    comps = [Component(name="app", path=".", kind="backend", commands=Commands(test=f'{PY} "{script}"'))]
    ctx = ctx_factory({"planner": plan(files=TWO), "implementer": writer(), "tester": writer("tests/test_nuevo.py")},
                      components=comps)
    ctx.db.create_task("Z6", "demo", "t", "req", "full")
    assert start(ctx, "Z6")["status"] == "deferred"
    assert count(ctx, "implementer") == 2 and count(ctx, "tester") == 1


def test_t07_failure_without_a_culprit_reruns_everyone(ctx_factory, tmp_path):
    counter, script = tmp_path / "n", tmp_path / "t.py"
    script.write_text(f"import pathlib, sys\np = pathlib.Path(r'{counter}')\nn = int(p.read_text()) + 1 if p.exists() "
                      "else 1\np.write_text(str(n))\nprint(['algo falló', 'todo bien'][min(n, 2) - 1])\n"
                      "sys.exit(0 if n >= 2 else 1)\n", encoding="utf-8")
    comps = [Component(name="app", path=".", kind="backend", commands=Commands(test=f'{PY} "{script}"'))]
    ctx = ctx_factory({"planner": plan(files=TWO), "implementer": writer(), "tester": writer("tests/test_nuevo.py")},
                      components=comps)
    ctx.db.create_task("Z7", "demo", "t", "req", "full")
    assert start(ctx, "Z7")["status"] == "done"
    assert count(ctx, "implementer") == 2 and count(ctx, "tester") == 2


def test_t08_attribution_rules():
    pl = {"traces": [{"id": "REQ-1", "how": "e2e"}, {"id": "REQ-2", "how": "code"}]}
    assert roles_for_failure([{"kind": "trace"}], [], pl) == ["e2e"]
    assert roles_for_failure([{"kind": "test", "tail": "FAIL tests\\test_a.py"}], ["tests/test_a.py"], pl) == \
        ["implementer", "tester"]
    assert roles_for_failure([{"kind": "lint", "tail": "sin rutas"}], ["a.py"], pl) is None
    assert roles_for_findings([{"file": "REQ-1"}], pl) == ["e2e", "implementer"]
    assert roles_for_findings([{"file": "req-2"}, {"file": "Dockerfile"}], pl) == ["devops", "implementer"]
    assert roles_for_findings([{"file": ""}], pl) is None


# ---------------------------------------------------------------- tope por tarea

def test_t09_task_time_budget_stops_retrying(ctx_factory, tmp_path):
    script = tmp_path / "t.py"
    script.write_text("import sys, uuid\nprint('fallo', uuid.uuid4().hex[:3] + 'zz')\nsys.exit(1)\n", encoding="utf-8")
    comps = [Component(name="app", path=".", kind="backend", commands=Commands(test=f'{PY} "{script}"'))]

    def slow_impl(call):
        ctx.db.add_active(call.task_id, 120)  # simula dos minutos de trabajo
        return writer()(call)

    ctx = ctx_factory({"planner": plan(), "implementer": slow_impl}, components=comps)
    ctx.profile.gates.max_retries = 5
    ctx.profile.gates.max_task_minutes = 1
    ctx.db.create_task("B9", "demo", "t", "req", "full")
    res = start(ctx, "B9")
    assert res["status"] == "deferred" and count(ctx, "implementer") == 1
    assert any("se agotó el tiempo de la tarea" in r["detail"] for r in ctx.db.backlog("demo") if r["kind"] == "deferred")
    assert ctx.db.task("B9")["active_s"] >= 120
