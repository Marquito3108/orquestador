"""Evidencia antes del revisor, clasificación de hallazgos y retomar sin reiniciar (ADR 0041)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from conftest import git, plan, writer

from orquestador import capture_flow, design, lessons, prompts, trace as tr
from orquestador.errors import OrqError
from orquestador.graph import resume, start
from orquestador.profile import Commands, Component, Design, Traceability, Workspace, save

PNG = b"\x89PNG\r\n\x1a\n"
PY = f'"{sys.executable}"'
OK_VISUAL = {"approved": True, "summary": "igual", "findings": [], "by_spec": [], "pending": [],
             "reviewed": ["SCR-1-360.png", "SCR-1-1440.png"]}


def seq(*outputs):
    calls = []

    def run(call):
        calls.append(call)
        out = outputs[min(len(calls), len(outputs)) - 1]
        return out(call) if callable(out) else out
    run.calls = calls
    return run


def main_has(repo: Path, name: str) -> bool:
    return name in git(repo, "ls-tree", "-r", "--name-only", "main").split()


def roles(ctx) -> list[str]:
    return [c.role for c in ctx.runner.calls]


def screen_case(sid: str = "SCR-1") -> dict:
    return {"id": sid, "route": "/vista", "state": "default", "widths": [360, 1440], "axe": False}


@pytest.fixture
def proto(repo) -> Path:
    root = repo / "prototipo"
    (root / "entrega").mkdir(parents=True)
    (root / "entrega" / "vista-360.png").write_bytes(PNG + b"v1")
    (root / "entrega" / "indice.md").write_text(
        "| Id | Pantalla | Imagen |\n|---|---|---|\n| SCR-1 | Vista | `vista-360.png` |\n",
        encoding="utf-8",
    )
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "v1")
    git(root, "tag", "v1")
    (repo / ".gitignore").write_text("prototipo/\nnode_modules/\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "ignora prototipo")
    return root


def _design_spec(**kw) -> Design:
    return Design(**{"source": "prototipo", "ref": "v1", "paths": ["entrega"], "index": "entrega/indice.md",
                     "screen_pattern": r"SCR-\d+", "preflight_screen": "SCR-1", **kw})


# ---------------------------------------------------------------- A: Evidencia antes del revisor

def test_a01_capture_runs_before_review_and_reviewer_sees_evidence(ctx_factory, proto, monkeypatch):
    order: list[str] = []

    def review(call):
        order.append("reviewer")
        return {"approved": True, "summary": "ok", "findings": [], "traces": [], "lessons": []}

    def sec(call):
        order.append("security")
        return {"approved": True, "summary": "ok", "findings": [], "traces": [], "lessons": []}

    def vis(call):
        order.append("visual")
        return OK_VISUAL

    ctx = ctx_factory({
        "planner": plan(files=["app.py"], screens=[screen_case()]),
        "implementer": writer("app.py"),
        "reviewer": review,
        "security": sec,
        "visual": vis,
    })
    comp = Component(name="web", path=".", kind="frontend",
                     commands=Commands(capture="fixture-capture",
                                       e2e=f'{PY} -c "print(\'1 passed\')"'))
    ctx.profile = ctx.profile.model_copy(update={
        "components": [comp],
        "design": _design_spec(),
        "quality": ctx.profile.quality.model_copy(update={"viewports": [360, 1440]}),
    })
    save(ctx.profile)

    monkeypatch.setattr(capture_flow, "preflight",
                        lambda p, r: {".": git(p.root_path, "rev-parse", "HEAD").strip()})

    def fake_capture(p, cwd, plan_, changed, out):
        order.append("capture")
        built = {"SCR-1": []}
        for w in (360, 1440):
            shot = out / f"SCR-1-{w}.png"
            shot.write_bytes(PNG)
            built["SCR-1"].append(shot.as_posix())
        return built

    monkeypatch.setattr(capture_flow, "capture_task", fake_capture)
    ctx.db.create_task("A1", "demo", "Pantalla", "ajusta SCR-1", "full")
    res = start(ctx, "A1")
    assert res["status"] == "done"
    assert order == ["capture", "reviewer", "security", "visual"]
    rev_prompt = next(c for c in ctx.runner.calls if c.role == "reviewer").prompt
    assert "SCR-1-360.png" in rev_prompt and "SCR-1-1440.png" in rev_prompt
    assert "E2E" in rev_prompt
    assert "Diseño de referencia" not in rev_prompt


def test_a02_backend_task_with_design_and_no_preflight_screen_does_not_stop(ctx_factory, repo, proto, monkeypatch):
    (repo / "api").mkdir()
    (repo / "api" / "service.py").write_text("v = 1\n", encoding="utf-8")
    (repo / "web").mkdir()
    (repo / "web" / "page.ts").write_text("export const x = 1;\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "estructura api y web")

    preflight_called = []

    def boom(*args, **kwargs):
        preflight_called.append(True)
        raise OrqError("design.preflight_screen debe señalar una pantalla conocida")

    monkeypatch.setattr(capture_flow, "preflight", boom)
    comps = [
        Component(name="api", path="api", kind="backend", languages=["python"],
                  commands=Commands(test=f'{PY} -c "print(1)"')),
        Component(name="web", path="web", kind="frontend", languages=["typescript"],
                  commands=Commands(capture="node capture.mjs")),
    ]
    ctx = ctx_factory(
        {"planner": plan(files=["api/service.py"], screens=[]), "implementer": writer("api/service.py", "v = 2\n")},
        components=comps,
        workspace=Workspace(isolation="worktree", base_branch="main", merge_on_close=True),
    )
    ctx.profile = ctx.profile.model_copy(update={
        "design": _design_spec(components=["web"], preflight_screen=""),
    })
    save(ctx.profile)

    ctx.db.create_task("A2", "demo", "Endpoint backend", "ajusta servicio backend", "full")
    res = start(ctx, "A2")
    assert res["status"] == "done"
    assert not preflight_called
    assert "visual" not in roles(ctx)
    assert main_has(repo, "api/service.py")


# ---------------------------------------------------------------- B: Clasificar el fallo antes de gastar una vuelta

@pytest.mark.parametrize("reported_cause", ["evidence", "test"])
def test_b01_good_code_without_e2e_or_capture_reaches_close_with_pending_and_never_merges(
    ctx_factory, repo, proto, reported_cause
):
    pl = plan(
        files=["app.py", "e2e/vista.spec.ts"],
        screens=[screen_case()],
        traces=[{"id": "AC-1", "how": "e2e", "detail": "verifica SCR-1"}],
    )
    reviewer = {
        "approved": False,
        "summary": "Faltan e2e ejecutada y capturas.",
        "findings": [{
            "severity": "blocker",
            "file": "e2e/vista.spec.ts",
            "cause": reported_cause,
            "message": "La e2e nunca se ejecutó contra la pila real. No hay capturas a 360 y 1440 px ni axe.",
        }],
        "traces": [{"id": "AC-1", "verdict": "missing", "note": "La e2e no se ejecutó contra la pila real."}],
        "lessons": ["Siempre levanta la pila local antes de pedir revisión."],
    }
    ctx = ctx_factory(
        {
            "planner": pl,
            "implementer": writer("app.py", "x = 2\n"),
            "e2e": writer("e2e/vista.spec.ts", "// AC-1\ntest('AC-1', () => {});\n"),
            "reviewer": reviewer,
        },
        components=[Component(name="web", path=".", kind="frontend",
                              commands=Commands(test=f'{PY} -c "print(1)"'))],
        workspace=Workspace(isolation="worktree", base_branch="main", merge_on_close=True),
    )
    ctx.profile = ctx.profile.model_copy(update={
        "design": _design_spec(preflight_screen=""),
        "trace": Traceability(prefixes=["AC"], test_prefixes=["AC"]),
    })
    save(ctx.profile)

    ctx.db.create_task("B1", "demo", "Pantalla sin e2e ni captura", "Implementa AC-1 en SCR-1", "full")
    res = start(ctx, "B1")

    assert res["status"] == "waiting_gate" and res["gate"]["gate"] == "CIERRE"
    assert res["values"]["retries"] == 0
    assert roles(ctx).count("implementer") == 1
    assert roles(ctx).count("e2e") == 1
    assert roles(ctx).count("reviewer") == 1
    assert "visual" not in roles(ctx)
    assert any("E2E" in w or "captura" in w.lower() or "evidencia" in w.lower() for w in res["gate"]["warnings"])
    assert "hola" in git(repo, "show", "main:app.py")
    assert lessons.all_("demo") == []


def test_b02_mixed_code_and_evidence_fixes_code_only_and_keeps_evidence_pending(ctx_factory, repo, proto):
    pl = plan(files=["app.py", "e2e/vista.spec.ts"], screens=[screen_case()])
    rev = seq(
        {
            "approved": False,
            "summary": "Hay un bug de navegación y falta ejecutar e2e.",
            "findings": [
                {"severity": "major", "file": "app.py", "cause": "code",
                 "message": "El botón Volver solo se pinta con un rol y deja al resto sin salida."},
                {"severity": "blocker", "file": "e2e/vista.spec.ts", "cause": "evidence",
                 "message": "La e2e y las capturas a 360 y 1440 px no se ejecutaron."},
            ],
            "traces": [],
            "lessons": [],
        },
        {"approved": True, "summary": "código corregido", "findings": [], "traces": [], "lessons": []},
    )
    impl_calls = []

    def impl(call):
        impl_calls.append(call)
        return writer("app.py", f"v = {len(impl_calls)}\n")(call)

    ctx = ctx_factory(
        {
            "planner": pl,
            "implementer": impl,
            "e2e": writer("e2e/vista.spec.ts", "test('ok', () => {});\n"),
            "reviewer": rev,
        },
        components=[Component(name="web", path=".", kind="frontend",
                              commands=Commands(test=f'{PY} -c "print(1)"'))],
        workspace=Workspace(isolation="worktree", base_branch="main", merge_on_close=True),
    )
    ctx.profile = ctx.profile.model_copy(update={"design": _design_spec(preflight_screen="")})
    save(ctx.profile)

    ctx.db.create_task("B2", "demo", "Causas mezcladas", "ajusta SCR-1", "full")
    res = start(ctx, "B2")

    assert res["status"] == "waiting_gate" and res["gate"]["gate"] == "CIERRE"
    assert len(impl_calls) == 2
    assert roles(ctx).count("e2e") == 1
    assert "botón Volver" in impl_calls[1].prompt
    assert "no se ejecutaron" not in impl_calls[1].prompt
    assert any("evidencia" in w.lower() or "captura" in w.lower() or "e2e" in w.lower() for w in res["gate"]["warnings"])
    assert "hola" in git(repo, "show", "main:app.py")


def test_b03_decision_finding_goes_to_backlog_and_close_without_calling_writers(ctx_factory, repo):
    rev = {
        "approved": False,
        "summary": "Falta definir el alcance.",
        "findings": [{
            "severity": "major",
            "file": "nuevo.py",
            "cause": "decision",
            "message": "La spec no define si este rol muestra 2 o 3 accesos.",
        }],
        "traces": [],
        "lessons": [],
    }
    ctx = ctx_factory(
        {"planner": plan(), "implementer": writer(), "reviewer": rev},
        workspace=Workspace(isolation="worktree", base_branch="main", merge_on_close=True),
    )
    ctx.db.create_task("B3", "demo", "Decisión pendiente", "req", "full")
    res = start(ctx, "B3")

    assert res["status"] == "waiting_gate" and res["gate"]["gate"] == "CIERRE"
    assert roles(ctx).count("implementer") == 1
    assert res["values"]["retries"] == 0
    assert any(r["kind"] == "question" and "2 o 3 accesos" in r["title"] + r["detail"] for r in ctx.db.backlog("demo"))
    assert any("2 o 3 accesos" in w for w in res["gate"]["warnings"])
    assert not main_has(repo, "nuevo.py")


def test_b04_real_findings_are_preserved_and_evidence_label_is_contrasted(ctx_factory, proto, monkeypatch):
    # 1. Cuando e2e y captura SÍ corrieron, un hallazgo etiquetado como `evidence` sobre código se contrasta y corrige.
    rev = seq(
        {
            "approved": False,
            "summary": "clases sin aplicar",
            "findings": [{
                "severity": "major",
                "file": "app.py",
                "cause": "evidence",
                "message": "Las clases CSS nuevas están definidas pero ninguna plantilla las usa.",
            }],
            "traces": [],
            "lessons": [],
        },
        {"approved": True, "summary": "ok", "findings": [], "traces": [], "lessons": []},
    )
    ctx = ctx_factory({
        "planner": plan(files=["app.py"], screens=[screen_case()]),
        "implementer": seq(writer("app.py", "v = 1\n"), writer("app.py", "v = 2\n")),
        "reviewer": rev,
        "visual": OK_VISUAL,
    })
    comp = Component(name="web", path=".", kind="frontend",
                     commands=Commands(capture="fixture-capture",
                                       e2e=f'{PY} -c "print(\'1 passed\')"'))
    ctx.profile = ctx.profile.model_copy(update={"components": [comp], "design": _design_spec()})
    save(ctx.profile)
    monkeypatch.setattr(capture_flow, "preflight",
                        lambda p, r: {".": git(p.root_path, "rev-parse", "HEAD").strip()})
    monkeypatch.setattr(capture_flow, "capture_task",
                        lambda p, cwd, pl, ch, out: {"SCR-1": [(out / f"SCR-1-{w}.png").write_bytes(PNG) and
                                                               (out / f"SCR-1-{w}.png").as_posix() for w in (360, 1440)]})
    ctx.db.create_task("B4", "demo", "Contraste", "cambia SCR-1", "full")
    res = start(ctx, "B4")
    assert res["status"] == "done"
    assert roles(ctx).count("implementer") == 2

    # 2. missing_findings: missing de código sí es major; missing por falta de ejecución de e2e no lo es.
    traced_plan = {"traces": [
        {"id": "REQ-1", "how": "code", "detail": "regla"},
        {"id": "AC-2", "how": "e2e", "detail": "flujo"},
    ]}
    verdicts = {
        "REQ-1": {"id": "REQ-1", "verdict": "missing", "note": "no se valida la entrada"},
        "AC-2": {"id": "AC-2", "verdict": "missing", "note": "la e2e no se ejecutó contra la pila"},
    }
    findings = tr.missing_findings(traced_plan, verdicts, evidence_state={"e2e_ran": False, "cited": {"AC-2": ["e2e/a.spec.ts"]}})
    assert [f["file"] for f in findings] == ["REQ-1"]


def test_b05_unknown_test_runner_does_not_pause_normal_retry(ctx_factory, proto, tmp_path, monkeypatch):
    counter = tmp_path / "n.txt"
    script = tmp_path / "custom_test.py"
    script.write_text(
        f"import pathlib, sys\np = pathlib.Path(r'{counter}')\nn = int(p.read_text()) + 1 if p.exists() else 1\n"
        "p.write_text(str(n))\nprint('custom runner output error', n)\nsys.exit(0 if n >= 2 else 1)\n",
        encoding="utf-8",
    )
    ctx = ctx_factory({
        "planner": plan(files=["app.py"], screens=[screen_case()]),
        "implementer": seq(writer("app.py", "v = 1\n"), writer("app.py", "v = 2\n")),
        "visual": OK_VISUAL,
    })
    comp = Component(name="web", path=".", kind="frontend",
                     commands=Commands(test=f'{PY} "{script}"',
                                       e2e=f'{PY} -c "print(\'1 passed\')"',
                                       capture="fixture-capture"))
    ctx.profile = ctx.profile.model_copy(update={"components": [comp], "design": _design_spec()})
    save(ctx.profile)
    monkeypatch.setattr(capture_flow, "preflight",
                        lambda p, r: {".": git(p.root_path, "rev-parse", "HEAD").strip()})
    monkeypatch.setattr(capture_flow, "capture_task",
                        lambda p, cwd, pl, ch, out: {"SCR-1": [(out / f"SCR-1-{w}.png").write_bytes(PNG) and
                                                               (out / f"SCR-1-{w}.png").as_posix() for w in (360, 1440)]})
    ctx.db.create_task("B5", "demo", "Runner desconocido", "ajusta SCR-1", "full")
    res = start(ctx, "B5")
    assert res["status"] == "done"
    assert roles(ctx).count("implementer") == 2


def test_b06_environmental_e2e_failure_pauses_and_resumes_without_calling_writers(ctx_factory, tmp_path):
    flag = tmp_path / "stack-up.txt"
    e2e_script = tmp_path / "e2e.py"
    e2e_script.write_text(
        f"import pathlib, sys\nif not pathlib.Path(r'{flag}').exists():\n"
        "    print('Error: connect ECONNREFUSED 127.0.0.1:4200')\n    sys.exit(1)\n"
        "print('1 passed')\n",
        encoding="utf-8",
    )
    comps = [Component(name="web", path=".", kind="frontend", commands=Commands(e2e=f'{PY} "{e2e_script}"'))]
    ctx = ctx_factory({"planner": plan(files=["app.py"]), "implementer": writer("app.py", "v = 1\n")}, components=comps)
    ctx.db.create_task("B6", "demo", "Entorno E2E caído", "req", "full")
    with pytest.raises(OrqError, match="checks:.*ECONNREFUSED"):
        start(ctx, "B6")
    assert ctx.db.task("B6")["status"] == "failed"
    assert roles(ctx).count("implementer") == 1
    assert "reviewer" not in roles(ctx)
    flag.write_text("up", encoding="utf-8")
    res = start(ctx, "B6")
    assert res["status"] == "done"
    assert roles(ctx).count("implementer") == 1


# ---------------------------------------------------------------- C: Retomar sin reiniciar

def test_c01_second_lap_runs_only_pointed_zone_and_review_gets_only_changed_files(ctx_factory):
    pl = plan(
        files=["a.py", "b.py", "tests/test_a.py"],
        traces=[
            {"id": "REQ-1", "how": "code", "detail": "regla en a.py"},
            {"id": "REQ-2", "how": "test", "detail": "caso vacío en tests/test_a.py"},
        ],
    )
    rev_calls = []

    def review(call):
        rev_calls.append(call)
        if len(rev_calls) == 1:
            return {
                "approved": False,
                "summary": "falta caso vacío en prueba",
                "findings": [{"severity": "major", "file": "tests/test_a.py", "cause": "test",
                              "message": "no afirma el caso vacío"}],
                "traces": [
                    {"id": "REQ-1", "verdict": "verified", "note": "cumplido en a.py"},
                    {"id": "REQ-2", "verdict": "partial", "note": "falta caso vacío"},
                ],
                "lessons": [],
            }
        return {
            "approved": True,
            "summary": "prueba corregida",
            "findings": [],
            "traces": [{"id": "REQ-2", "verdict": "verified", "note": "ahora sí afirma caso vacío"}],
            "lessons": [],
        }

    def impl(call):
        (call.cwd / "a.py").write_text("def f(x): return x\n", encoding="utf-8")
        (call.cwd / "b.py").write_text("def g(x): return x + 1\n", encoding="utf-8")
        return {"summary": "escribí a.py y b.py", "files": ["a.py", "b.py"], "verified": [], "blocked": []}

    tester = seq(
        writer("tests/test_a.py", "# REQ-2\ndef test_ok(): assert True\n"),
        writer("tests/test_a.py", "# REQ-2\ndef test_ok(): assert True\ndef test_empty(): assert True\n"),
    )
    ctx = ctx_factory({"planner": pl, "implementer": impl, "tester": tester, "reviewer": review})
    ctx.profile.trace = Traceability(prefixes=["REQ"])
    ctx.db.create_task("C1", "demo", "Incremental", "REQ-1 REQ-2", "full")
    res = start(ctx, "C1")

    assert res["status"] == "done"
    assert roles(ctx).count("implementer") == 1
    assert roles(ctx).count("tester") == 2
    assert len(rev_calls) == 2
    diff_section = rev_calls[1].prompt.split("## Diff", 1)[1]
    assert "tests/test_a.py" in diff_section
    assert "a.py" not in diff_section.replace("tests/test_a.py", "")
    assert "b.py" not in diff_section
    assert "no afirma el caso vacío" in rev_calls[1].prompt
    assert "REQ-1" in rev_calls[1].prompt
    assert res["values"]["review"]["traces"]["REQ-1"]["verdict"] == "verified"
    assert res["values"]["review"]["traces"]["REQ-2"]["verdict"] == "verified"


def test_c02_verified_trace_is_re_reviewed_when_its_file_changes(ctx_factory):
    pl = plan(
        files=["a.py", "b.py"],
        traces=[
            {"id": "REQ-1", "how": "code", "detail": "a.py"},
            {"id": "REQ-2", "how": "code", "detail": "b.py"},
        ],
    )
    rev_calls = []

    def review(call):
        rev_calls.append(call)
        if len(rev_calls) == 1:
            return {
                "approved": False,
                "summary": "falta b.py",
                "findings": [{"severity": "major", "file": "b.py", "cause": "code", "message": "falta validar b"}],
                "traces": [
                    {"id": "REQ-1", "verdict": "verified", "note": "ok en a.py"},
                    {"id": "REQ-2", "verdict": "partial", "note": "incompleto"},
                ],
                "lessons": [],
            }
        # En vuelta 2, a.py cambió: si el revisor no vuelve a verificar REQ-1, no debe quedar como verified heredado.
        return {
            "approved": True,
            "summary": "ok b.py",
            "findings": [],
            "traces": [{"id": "REQ-2", "verdict": "verified", "note": "ok"}],
            "lessons": [],
        }

    lap = {"n": 0}

    def impl(call):
        lap["n"] += 1
        (call.cwd / "a.py").write_text(f"a = {lap['n']}\n", encoding="utf-8")
        (call.cwd / "b.py").write_text(f"b = {lap['n']}\n", encoding="utf-8")
        return {"summary": "ok", "files": ["a.py", "b.py"], "verified": [], "blocked": []}

    ctx = ctx_factory({"planner": pl, "implementer": impl, "reviewer": review})
    ctx.profile.trace = Traceability(prefixes=["REQ"])
    ctx.db.create_task("C2", "demo", "Invalida verificado", "REQ-1 REQ-2", "full")
    res = start(ctx, "C2")

    assert res["status"] == "done"
    assert len(rev_calls) == 2
    diff_section = rev_calls[1].prompt.split("## Diff", 1)[1]
    assert "a.py" in diff_section and "b.py" in diff_section
    assert "REQ-1" not in res["values"]["review"]["traces"] or res["values"]["review"]["traces"]["REQ-1"]["verdict"] != "verified"


def test_c03_reopen_deferred_flaky_check_passes_without_calling_writers(ctx_factory, tmp_path):
    counter = tmp_path / "runs.txt"
    script = tmp_path / "flaky.py"
    script.write_text(
        f"import pathlib, sys\np = pathlib.Path(r'{counter}')\nn = int(p.read_text()) + 1 if p.exists() else 1\n"
        "p.write_text(str(n))\n"
        "if n <= 2:\n"
        "    print(['fallo alfa', 'fallo beta'][n - 1])\n"
        "    sys.exit(1)\n"
        "print('todo en verde')\n",
        encoding="utf-8",
    )
    comps = [Component(name="app", path=".", kind="backend", commands=Commands(test=f'{PY} "{script}"'))]
    ctx = ctx_factory({"planner": plan(files=["nuevo.py"]), "implementer": writer()}, components=comps)
    ctx.db.create_task("C3", "demo", "Prueba intermitente", "req", "full")

    first = start(ctx, "C3")
    assert first["status"] == "deferred"
    assert roles(ctx).count("implementer") == 2

    reopened = start(ctx, "C3")
    assert reopened["status"] == "done"
    assert roles(ctx).count("implementer") == 2  # pasó los checks al reabrir sin volver a llamar escritores


def test_c04_reopen_deferred_review_runs_only_pointed_zone(ctx_factory):
    pl = plan(files=["app.py", "tests/test_app.py"])
    rev = seq(
        {"approved": False, "summary": "falla 1", "traces": [], "lessons": [],
         "findings": [{"severity": "major", "file": "tests/test_app.py", "cause": "test", "message": "error alfa"}]},
        {"approved": False, "summary": "falla 2", "traces": [], "lessons": [],
         "findings": [{"severity": "major", "file": "tests/test_app.py", "cause": "test", "message": "error beta"}]},
        {"approved": True, "summary": "ok", "findings": [], "traces": [], "lessons": []},
    )
    ctx = ctx_factory({
        "planner": pl,
        "implementer": writer("app.py"),
        "tester": seq(
            writer("tests/test_app.py", "t = 1\n"),
            writer("tests/test_app.py", "t = 2\n"),
            writer("tests/test_app.py", "t = 3\n"),
        ),
        "reviewer": rev,
    })
    ctx.db.create_task("C4", "demo", "Reapertura revisión", "req", "full")

    assert start(ctx, "C4")["status"] == "deferred"
    assert roles(ctx).count("implementer") == 1
    assert roles(ctx).count("tester") == 2

    assert start(ctx, "C4")["status"] == "done"
    assert roles(ctx).count("implementer") == 1
    assert roles(ctx).count("tester") == 3


def test_c05_reopen_deferred_missing_capture_goes_to_capture(ctx_factory, proto, monkeypatch):
    from orquestador import graph as gr
    ctx = ctx_factory({
        "planner": plan(files=["app.py"], screens=[screen_case()]),
        "implementer": writer("app.py", "v = 1\n"),
        "visual": OK_VISUAL,
    })
    comp = Component(name="web", path=".", kind="frontend",
                     commands=Commands(test=f'{PY} -c "print(\'1 passed\')"',
                                       e2e=f'{PY} -c "print(\'1 passed\')"',
                                       capture="fixture-capture"))
    ctx.profile = ctx.profile.model_copy(update={"components": [comp], "design": _design_spec()})
    save(ctx.profile)
    monkeypatch.setattr(capture_flow, "preflight",
                        lambda p, r: {".": git(p.root_path, "rev-parse", "HEAD").strip()})
    captures = {"n": 0}

    def fake_capture(p, cwd, pl, ch, out):
        captures["n"] += 1
        out.mkdir(parents=True, exist_ok=True)
        return {"SCR-1": [((out / f"SCR-1-{w}.png").write_bytes(PNG) and (out / f"SCR-1-{w}.png").as_posix())
                          for w in (360, 1440)]}

    monkeypatch.setattr(capture_flow, "capture_task", fake_capture)
    ctx.db.create_task("C5", "demo", "Reapertura captura", "ajusta SCR-1", "supervised")
    first = start(ctx, "C5")
    assert first["status"] == "waiting_gate"
    mid = resume(ctx, "C5", {"decision": "approve", "hash": first["gate"]["hash"], "by": "u"})
    assert mid["status"] == "waiting_gate" and mid["gate"]["gate"] == "CIERRE"
    assert captures["n"] == 1
    assert roles(ctx).count("implementer") == 1

    # Simula que quedó deferred por falta de captura con el worktree vivo.
    with gr._Checkpointer() as cp:
        g = gr.build(ctx, cp)
        g.update_state({"configurable": {"thread_id": "C5"}},
                       {"status": "deferred", "last_failure_stage": "capture",
                        "detail": "faltaba evidencia de captura", "capture_evidence": None})
    ctx.db.set_status("C5", "deferred", "faltaba evidencia de captura")

    reopened = start(ctx, "C5")
    assert reopened["status"] == "waiting_gate" and reopened["gate"]["gate"] == "CIERRE"
    assert captures["n"] == 2
    assert roles(ctx).count("implementer") == 1  # fue directo a capture sin volver a llamar escritores

