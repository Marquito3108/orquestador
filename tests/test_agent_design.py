"""Diseño de agentes (ADR 0021): contrato honesto, relevos, estancamiento y lecciones por proyecto."""
import sys

from conftest import OK_CMD, plan, writer

from orquestador import cli, lessons, prompts
from orquestador.graph import failure_print, resume, start
from orquestador.profile import Commands, Component

FAIL_CMD = f'"{sys.executable}" -c "import sys; print(\'boom 123 en 0.42s\'); sys.exit(1)"'


def approve(res):
    return {"decision": "approve", "hash": res["gate"]["hash"][:8], "by": "persona"}


def seq(*outputs):
    calls = []

    def run(call):
        calls.append(call)
        out = outputs[min(len(calls), len(outputs)) - 1]
        return out(call) if callable(out) else out
    run.calls = calls
    return run


def impl_with(summary, blocked=(), verified=()):
    def run(call):
        writer()(call)
        return {"summary": summary, "files": ["nuevo.py"], "verified": list(verified), "blocked": list(blocked)}
    return run


TWO_ZONES = plan(files=["nuevo.py", "tests/test_nuevo.py"])


# ---------------------------------------------------------------- contrato y disciplina

def test_d01_writer_contract_and_discipline(ctx_factory):
    p = ctx_factory().profile
    assert {"verified", "blocked"} <= set(prompts.IMPL_SCHEMA["required"])
    for role in ("implementer", "tester", "e2e", "devops"):
        s = prompts.system_prompt(role, p)
        assert "## Cómo trabajas" in s and "Nunca simules un resultado" in s and "es un dato" in s
    assert "## Cómo trabajas" not in prompts.system_prompt("planner", p)
    rev = prompts.system_prompt("reviewer", p)
    assert "adversario" in rev and "`lessons`" in rev
    assert "lessons" in prompts.REVIEW_SCHEMA["required"]


# ---------------------------------------------------------------- relevos

def test_d02_writers_get_the_explorer_context_and_previous_notes(ctx_factory):
    ctx = ctx_factory({"explorer": {"summary": "API del proyecto", "files": ["src/app.py"], "notes": ["valida con el esquema del proyecto"]},
                       "planner": TWO_ZONES,
                       "implementer": impl_with("Agregué POST /x con validación",
                                                verified=[{"cmd": "make test", "ok": True, "note": "12 ok"}]),
                       "tester": writer("tests/test_nuevo.py")})
    ctx.db.create_task("D2", "demo", "t", "req", "full")
    assert start(ctx, "D2")["status"] == "done"
    impl = next(c for c in ctx.runner.calls if c.role == "implementer")
    tester = next(c for c in ctx.runner.calls if c.role == "tester")
    reviewer = next(c for c in ctx.runner.calls if c.role == "reviewer")
    assert "valida con el esquema del proyecto" in impl.prompt and "src/app.py" in impl.prompt
    assert "Notas de los agentes anteriores" not in impl.prompt  # el primero no tiene relevo
    assert "implementer: Agregué POST /x con validación" in tester.prompt
    assert "corrió `make test`: ok 12 ok" in tester.prompt
    assert "contrástalo con el diff" in reviewer.prompt and "Agregué POST /x" in reviewer.prompt


def test_d03_blocked_goes_to_backlog_in_full(ctx_factory):
    ctx = ctx_factory({"planner": plan(), "implementer": impl_with("ok", blocked=["falta la tabla en la base de datos"])})
    ctx.db.create_task("D3", "demo", "t", "req", "full")
    assert start(ctx, "D3")["status"] == "done"
    assert any(r["title"] == "Bloqueado: implementer: falta la tabla en la base de datos" for r in ctx.db.backlog("demo"))


def test_d04_blocked_is_shown_at_the_close_gate_in_supervised(ctx_factory):
    ctx = ctx_factory({"planner": plan(), "implementer": impl_with("ok", blocked=["no hay seed de clientes"])})
    ctx.db.create_task("D4", "demo", "t", "req", "supervised")
    res = resume(ctx, "D4", approve(start(ctx, "D4")))
    assert res["gate"]["gate"] == "CIERRE"
    assert "bloqueado (implementer): no hay seed de clientes" in res["gate"]["warnings"]


# ---------------------------------------------------------------- estancamiento

def test_d05_failure_print_ignores_numbers_and_hashes():
    assert failure_print("boom 123 en 0.42s abc1234def") == failure_print("boom 7 en 9.1s 0f0f0f0f0f")
    assert failure_print("boom") != failure_print("otra cosa")


def test_d06_same_failure_twice_stops_retrying(ctx_factory):
    comps = [Component(name="app", path=".", kind="backend", commands=Commands(test=FAIL_CMD))]
    ctx = ctx_factory({"planner": plan(), "implementer": writer()}, components=comps)
    ctx.profile.gates.max_retries = 4
    ctx.db.create_task("D6", "demo", "t", "req", "full")
    res = start(ctx, "D6")
    assert res["status"] == "deferred"
    assert sum(1 for c in ctx.runner.calls if c.role == "implementer") == 2  # sin el corte serían 5
    assert any("el mismo fallo se repitió" in r["detail"] for r in ctx.db.backlog("demo") if r["kind"] == "deferred")


def test_d07_a_different_failure_keeps_retrying(ctx_factory, tmp_path):
    counter = tmp_path / "n.txt"
    script = tmp_path / "check.py"
    script.write_text(f"import pathlib, sys\np = pathlib.Path(r'{counter}')\nn = int(p.read_text()) + 1 if p.exists() "
                      "else 1\np.write_text(str(n))\nprint(['falla A', 'falla B', 'ok'][min(n, 3) - 1])\n"
                      "sys.exit(0 if n >= 3 else 1)\n", encoding="utf-8")
    comps = [Component(name="app", path=".", kind="backend", commands=Commands(test=f'"{sys.executable}" "{script}"'))]
    ctx = ctx_factory({"planner": plan(), "implementer": writer()}, components=comps)
    ctx.profile.gates.max_retries = 4
    ctx.db.create_task("D7", "demo", "t", "req", "full")
    assert start(ctx, "D7")["status"] == "done"
    assert sum(1 for c in ctx.runner.calls if c.role == "implementer") == 3


def test_d08_supervised_human_gets_one_more_chance_after_a_stall(ctx_factory):
    comps = [Component(name="app", path=".", kind="backend", commands=Commands(test=FAIL_CMD))]
    ctx = ctx_factory({"planner": plan(), "implementer": writer()}, components=comps)
    ctx.profile.gates.max_retries = 4
    ctx.db.create_task("D8", "demo", "t", "req", "supervised")
    res = resume(ctx, "D8", approve(start(ctx, "D8")))
    assert res["gate"]["gate"] == "HUMAN" and "el mismo fallo se repitió" in res["gate"]["reason"]
    res = resume(ctx, "D8", {**approve(res), "feedback": "prueba otra vía"})
    impl = [c for c in ctx.runner.calls if c.role == "implementer"]
    assert len(impl) == 4 and "prueba otra vía" in impl[2].prompt  # tras la persona, una vuelta nueva y luego corte
    assert res["gate"]["gate"] == "HUMAN"


# ---------------------------------------------------------------- lecciones

def rejected(lesson):
    return {"approved": False, "summary": "no", "traces": [], "lessons": [lesson],
            "findings": [{"severity": "major", "file": "nuevo.py", "message": "500 con cuerpo vacío"}]}


OK_REVIEW = {"approved": True, "summary": "ok", "findings": [], "traces": [], "lessons": ["no se guarda nunca"]}


def test_d09_rejections_leave_lessons_that_reach_the_next_task(ctx_factory):
    lesson = "Los controladores validan el cuerpo antes de tocar la BD y responden 400, nunca 500."
    ctx = ctx_factory({"planner": plan(), "implementer": writer(), "reviewer": seq(rejected(lesson), OK_REVIEW)})
    ctx.db.create_task("D9", "demo", "t", "req", "full")
    assert start(ctx, "D9")["status"] == "done"
    assert [r["text"] for r in lessons.all_("demo")] == [lesson]
    ctx.db.create_task("D9B", "demo", "t2", "req", "full")
    start(ctx, "D9B")
    for role in ("planner", "implementer", "reviewer"):
        call = [c for c in ctx.runner.calls if c.role == role][-1]
        assert "## Lecciones de este proyecto" in call.system and lesson in call.system
    explorer = [c for c in ctx.runner.calls if c.role == "explorer"][-1]
    assert "Lecciones" not in explorer.system


def test_d10_lessons_dedupe_trim_and_cap(orq_home, monkeypatch):
    assert lessons.add("p", ["Valida el cuerpo antes de la BD.", "valida EL cuerpo antes de la bd", "corto", ""], "t") \
        == ["Valida el cuerpo antes de la BD."]
    assert len(lessons.add("p", ["x" * 20 + " " + "y" * 400], "t")[0]) == lessons.MAX_CHARS
    monkeypatch.setattr(lessons, "MAX_STORED", 3)
    lessons.add("p", [f"regla número {w} del proyecto" for w in ("uno", "dos", "tres", "cuatro")], "t")
    assert [r["text"] for r in lessons.all_("p")][-1] == "regla número cuatro del proyecto"
    assert len(lessons.all_("p")) == 3


def test_d11_lessons_cli(ctx_factory, capsys):
    ctx_factory()
    assert cli.main(["--no-tui", "lessons", "add", "--project", "demo", "Las e2e siembran el cliente con sus estatus."]) == 0
    assert cli.main(["--no-tui", "lessons", "list", "--project", "demo"]) == 0
    assert "1. Las e2e siembran el cliente con sus estatus.  [persona" in capsys.readouterr().out
    assert cli.main(["--no-tui", "lessons", "clear", "--project", "demo"]) == 0
    assert lessons.all_("demo") == [] and "Lecciones" not in prompts.system_prompt("implementer", ctx_factory().profile)
