"""Trazabilidad de specs, comandos e2e/audit/setup, reglas de calidad y evidencia de cierre (ADR 0019 y 0020).

Los prefijos de ids son de ejemplo: el orquestador no trae ninguno fijo; cada proyecto declara los suyos.
"""
import json
import sys

import pytest
from conftest import OK_CMD, plan, writer
from rich.console import Console

from orquestador import cli, prompts
from orquestador import trace as tr
from orquestador import workspace as ws
from orquestador.detect import detect
from orquestador.errors import OrqError
from orquestador.graph import resume, start
from orquestador.init import DefaultsAsker, run_init
from orquestador.profile import Commands, Component, Jira, ProjectProfile, Quality, Traceability, save


@pytest.fixture(autouse=True)
def example_prefixes(monkeypatch):
    """Este módulo usa prefijos de ejemplo. El perfil por omisión no trae ninguno."""
    import conftest
    original = conftest.make_profile

    def with_prefixes(root, *a, **kw):
        p = original(root, *a, **kw)
        p.trace = Traceability(prefixes=["REQ", "US", "AC"], test_prefixes=["AC"])
        save(p)
        return p
    monkeypatch.setattr(conftest, "make_profile", with_prefixes)

PY = f'"{sys.executable}"'
FAIL_CMD = f'{PY} -c "import sys; print(\'2 critical\'); sys.exit(1)"'


def approve(res):
    return {"decision": "approve", "hash": res["gate"]["hash"][:8], "by": "persona"}


def script(tmp_path, name, code):
    f = tmp_path / name
    f.write_text(code, encoding="utf-8")
    return f'{PY} "{f}"'


def comp(**cmds):
    return [Component(name="app", path=".", kind="backend", languages=["python"],
                      commands=Commands(**{"test": OK_CMD, **cmds}))]


def seq(*outputs):
    """Script de agente que devuelve una salida distinta en cada llamada (la última se repite)."""
    calls = []

    def run(call):
        calls.append(call)
        out = outputs[min(len(calls), len(outputs)) - 1]
        return out(call) if callable(out) else out
    run.calls = calls
    return run


TRACE = [{"id": "REQ-010", "how": "code", "detail": "regla"}]


# ---------------------------------------------------------------- ids y huecos del plan

def test_t01_ids_in_text_unique_and_in_order(ctx_factory):
    p = ctx_factory().profile
    assert tr.ids_in("Cumplir req-120, US-018 y REQ-120; US-088. Nada de X-1.", p) == ["REQ-120", "US-018", "US-088"]
    p.trace.enabled = False
    assert tr.ids_in("REQ-120", p) == []


def test_t01b_nothing_is_traced_without_prefixes(repo):
    p = ProjectProfile(name="x", slug="x", root=str(repo), architecture="otro")
    assert p.trace.pattern() is None and tr.ids_in("REQ-1 AC-2 RN-3 HU-4", p) == []
    assert tr.plan_gaps("REQ-1 AC-2", plan(), p) == []


def test_t01c_custom_prefixes_pattern_and_jira_keys(repo):
    p = ProjectProfile(name="x", slug="x", root=str(repo), architecture="otro",
                       trace=Traceability(prefixes=["sr", "UC"]), jira=Jira(project_keys=["UC"]))
    assert tr.ids_in("SR-7 y UC-9 (clave de Jira) y REQ-1", p) == ["SR-7"]
    p.trace = Traceability(id_pattern=r"\b\d+\.\d+\.\d+\b")
    assert tr.ids_in("cumple 4.2.1 y 4.2.1", p) == ["4.2.1"]


def test_t01d_prefixes_are_detected_from_the_corpus(tmp_path):
    (tmp_path / "specs").mkdir()
    (tmp_path / "specs" / "a.md").write_text("SR-1 SR-2 SR-3 UC-10 UC-11 UC-10 CA-1 CA-2 CA-7 UTF-8 UTF-8 UTF-8 "
                                             "ISO-9001 ISO-9001 ISO-27001 V-1 V-2 V-3 BUG-1 BUG-1 BUG-1", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET-1 SECRET-2 SECRET-3", encoding="utf-8")
    texts = tr.corpus_texts(tmp_path, ["specs", ".env"])
    found = tr.detect_prefixes(texts)
    assert set(found) == {"SR", "UC", "CA"}  # siglas conocidas, un solo número y secretos quedan fuera
    assert set(tr.detect_prefixes(texts, exclude=["uc"])) == {"SR", "CA"}
    assert tr.acceptance_prefixes(found) == ["CA"]


def test_t02_plan_gaps(ctx_factory):
    p = ctx_factory().profile
    req = "REQ-010, AC-005 y US-088"
    pl = plan(files=["app.py"], traces=[{"id": "REQ-010", "how": "code"}, {"id": "AC-005", "how": "code"},
                                         {"id": "US-088", "how": "out_of_scope", "detail": "otro sprint"}])
    gaps = tr.plan_gaps(req, pl, p)
    assert any(g.startswith("AC-005") and "necesita una prueba" in g for g in gaps)
    assert not any(g.startswith(("REQ-010", "US-088")) for g in gaps)
    pl = plan(files=["app.py"], traces=[{"id": "AC-005", "how": "test"}])
    assert any("no lista archivos de pruebas" in g for g in tr.plan_gaps("AC-005", pl, p))
    assert any("REQ-010: el plan no dice" in g for g in tr.plan_gaps("REQ-010", plan(), p))


def test_t03_planner_completes_the_trace_once_before_the_gate(ctx_factory):
    planner = seq(plan(), plan(traces=TRACE))
    ctx = ctx_factory({"planner": planner, "implementer": writer()})
    ctx.db.create_task("TR3", "demo", "t", "Implementar REQ-010", "supervised")
    res = start(ctx, "TR3")
    assert len(planner.calls) == 2
    assert "huecos de trazabilidad" in planner.calls[1].prompt and "REQ-010" in planner.calls[1].prompt
    assert "REQ-010" in planner.calls[0].prompt  # el primer prompt ya lista los ids del requerimiento
    assert res["gate"]["gate"] == "PLAN" and not any("trazabilidad" in w for w in res["gate"]["warnings"])


def test_t04_remaining_gaps_warn_in_supervised_and_go_to_backlog_in_full(ctx_factory):
    ctx = ctx_factory({"planner": plan(), "implementer": writer()})
    ctx.db.create_task("TR4S", "demo", "t", "Implementar REQ-010", "supervised")
    res = start(ctx, "TR4S")
    assert any(w.startswith("trazabilidad: REQ-010") for w in res["gate"]["warnings"])
    ctx.db.create_task("TR4F", "demo", "t", "Implementar REQ-010", "full")
    assert start(ctx, "TR4F")["status"] == "done"  # full no se detiene por un hueco
    titles = [r["title"] for r in ctx.db.backlog("demo") if r["task_id"] == "TR4F"]
    assert any(t.startswith("Hueco de trazabilidad: REQ-010") for t in titles)


def test_t05_out_of_scope_is_never_silent_in_full(ctx_factory):
    pl = plan(traces=[{"id": "US-088", "how": "out_of_scope", "detail": "falta el contrato"}])
    ctx = ctx_factory({"planner": pl, "implementer": writer()})
    ctx.db.create_task("TR5", "demo", "t", "US-088", "full")
    assert start(ctx, "TR5")["status"] == "done"
    rows = [r for r in ctx.db.backlog("demo") if r["title"] == "Fuera de alcance: US-088"]
    assert rows and rows[0]["detail"] == "falta el contrato"


def test_t05b_po_cannot_close_trace_records(ctx_factory):
    """ADR 0028: que el id esté en la spec no responde un hueco; el PO lo ve, pero no lo cierra ni lo reescribe."""
    def po(call):
        po.calls.append(call)
        return {"verdict": "resuelta", "title": "ignorar", "detail": "la spec ya lo dice", "reason": "está en la spec"}
    po.calls = []
    pl = plan(traces=[{"id": "US-088", "how": "out_of_scope", "detail": "falta el contrato"}])
    ctx = ctx_factory({"planner": pl, "implementer": writer(), "po": po})
    ctx.db.create_task("TR5B", "demo", "t", "Implementar REQ-010 y US-088", "full")
    assert start(ctx, "TR5B")["status"] == "done"
    rows = {r["title"]: r for r in ctx.db.backlog("demo") if r["task_id"] == "TR5B"}
    assert any(t.startswith("Hueco de trazabilidad: REQ-010") for t in rows)
    assert rows["Fuera de alcance: US-088"]["detail"] == "falta el contrato"
    assert "ignorar" not in rows
    assert any("Fuera de alcance: US-088" in c.prompt for c in po.calls)  # sí pasó por el PO (ADR 0025)


def test_t06_normalize_plan_validates_traces():
    out = prompts.normalize_plan(plan(traces=[{"id": " ac-1 ", "how": "test"}]))
    assert out["traces"] == [{"id": "AC-1", "how": "test", "detail": ""}]
    assert prompts.normalize_plan(plan())["traces"] == []
    with pytest.raises(OrqError, match="`how`"):
        prompts.normalize_plan(plan(traces=[{"id": "AC-1", "how": "magia"}]))
    with pytest.raises(OrqError, match="traces"):
        prompts.normalize_plan(plan(traces=[{"how": "test"}]))


# ---------------------------------------------------------------- pruebas que citan el id

def test_t07_tested_id_must_be_cited_by_a_test_or_the_task_retries(ctx_factory):
    pl = plan(files=["nuevo.py", "tests/test_nuevo.py"], traces=[{"id": "AC-001", "how": "test", "detail": ""}])
    tester = seq(writer("tests/test_nuevo.py", "def test_x():\n    assert True\n"),
                 writer("tests/test_nuevo.py", 'def test_x():\n    """AC-001: el valor es 1."""\n    assert 1 == 1\n'))
    ctx = ctx_factory({"planner": pl, "implementer": writer(), "tester": tester})
    ctx.db.create_task("TR7", "demo", "t", "Cumplir AC-001", "full")
    res = start(ctx, "TR7")
    assert res["status"] == "done", res["values"].get("detail")
    assert len(tester.calls) == 2 and "Ningún archivo de prueba cita estos ids: AC-001" in tester.calls[1].prompt
    trace_check = next(c for c in res["values"]["checks"] if c["kind"] == "trace")
    assert trace_check["ok"] and trace_check["cited"]["AC-001"] == ["tests/test_nuevo.py"]


def test_t08_a_test_that_already_exists_counts_as_citation(ctx_factory, repo):
    (repo / "tests").mkdir()
    (repo / "tests" / "test_viejo.py").write_text("# AC-002 cubierto\n", encoding="utf-8")
    from conftest import git
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "prueba previa")
    pl = plan(files=["nuevo.py", "tests/test_nuevo.py"], traces=[{"id": "AC-002", "how": "test", "detail": ""}])
    ctx = ctx_factory({"planner": pl, "implementer": writer(), "tester": writer("tests/test_nuevo.py", "x = 1\n")})
    ctx.db.create_task("TR8", "demo", "t", "AC-002", "full")
    assert start(ctx, "TR8")["status"] == "done"


# ---------------------------------------------------------------- comandos e2e, audit y setup

def test_t09_failing_audit_is_advisory(ctx_factory):
    ctx = ctx_factory({"planner": plan(), "implementer": writer()}, components=comp(audit=FAIL_CMD))
    ctx.db.create_task("TR9F", "demo", "t", "req", "full")
    res = start(ctx, "TR9F")
    assert res["status"] == "done" and res["values"]["retries"] == 0
    assert any(r["kind"] == "decision" and r["title"].startswith("audit de app con avisos")
               for r in ctx.db.backlog("demo"))
    ctx.db.create_task("TR9S", "demo", "t", "req", "supervised")
    res = resume(ctx, "TR9S", approve(start(ctx, "TR9S")))
    assert res["gate"]["gate"] == "CIERRE"
    assert any("consultivo" in w for w in res["gate"]["warnings"])
    assert [c["advisory"] for c in res["gate"]["checks"] if c["kind"] == "audit"] == [True]


def test_t10_failing_e2e_blocks_like_test(ctx_factory):
    ctx = ctx_factory({"planner": plan(), "implementer": writer()}, components=comp(e2e=FAIL_CMD))
    ctx.db.create_task("TR10", "demo", "t", "req", "full")
    res = start(ctx, "TR10")
    assert res["status"] == "deferred"
    assert sum(1 for c in ctx.runner.calls if c.role == "implementer") == 2


def test_t11_audit_can_be_made_blocking(ctx_factory):
    ctx = ctx_factory({"planner": plan(), "implementer": writer()}, components=comp(audit=FAIL_CMD))
    ctx.profile.quality = Quality(advisory_checks=[])
    ctx.db.create_task("TR11", "demo", "t", "req", "full")
    assert start(ctx, "TR11")["status"] == "deferred"


def test_t12_setup_runs_before_the_checks(ctx_factory, tmp_path):
    marker = tmp_path / "bd-arriba.txt"
    setup = script(tmp_path, "setup.py", f"open(r'{marker}', 'w').write('ok')\n")
    check = script(tmp_path, "check.py", f"import os, sys\nsys.exit(0 if os.path.exists(r'{marker}') else 1)\n")
    ctx = ctx_factory({"planner": plan(), "implementer": writer()}, components=comp(test=check, setup=setup))
    ctx.db.create_task("TR12", "demo", "t", "req", "full")
    assert start(ctx, "TR12")["status"] == "done"


def test_t13_failed_setup_fails_the_task_not_the_code(ctx_factory, tmp_path):
    bad = script(tmp_path, "setup.py", "import sys\nprint('sin docker')\nsys.exit(3)\n")
    ctx = ctx_factory({"planner": plan(), "implementer": writer()}, components=comp(setup=bad))
    ctx.db.create_task("TR13", "demo", "t", "req", "full")
    with pytest.raises(OrqError, match="setup de app"):
        start(ctx, "TR13")
    assert ctx.db.task("TR13")["status"] == "failed"
    assert sum(1 for c in ctx.runner.calls if c.role == "implementer") == 1  # nadie reintentó el código


def test_t14_suite_that_does_not_finish_gets_a_hint(tmp_path):
    hang = script(tmp_path, "hang.py", "import time\nprint('3 passed')\ntime.sleep(30)\n")
    ok, code, out = ws._run(hang, tmp_path, 2, "test")
    assert not ok and code == -1 and "no terminó sola" in out
    assert "no terminó sola" not in ws._run(hang, tmp_path, 2, "build")[2]


def test_t15_detect_proposes_e2e_and_audit(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({
        "name": "web", "scripts": {"build": "ng build", "test": "ng test", "e2e": "playwright test"},
        "dependencies": {"@angular/core": "17"}}), encoding="utf-8")
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    c = detect(tmp_path).components[0]
    assert c.commands.e2e == "npm run e2e"
    assert c.commands.audit == "npm audit --omit=dev --audit-level=high"
    assert [k for k, _ in c.commands.items()] == ["build", "test", "e2e", "audit"]


def test_t16_init_asks_for_setup_and_keeps_e2e_and_audit(repo):
    (repo / "package.json").write_text(json.dumps({"name": "api", "scripts": {"test": "jest", "test:e2e": "jest e2e"},
                                                   "dependencies": {"express": "4"}}), encoding="utf-8")
    p = run_init(repo, DefaultsAsker({"Motor de agentes": "fake", "¿Ajustar tipo/lenguajes/comandos": True,
                                      "Comando setup de": "docker compose up -d mongo"}), Console(quiet=True))
    api = next(c for c in p.components if c.name == "api")
    assert api.commands.setup == "docker compose up -d mongo"
    assert api.commands.e2e == "npm run test:e2e" and api.commands.audit.startswith("npm audit")
    assert "npm run test:e2e" in p.permissions.allowed_commands
    assert "docker compose up -d mongo" not in p.permissions.allowed_commands  # setup lo corre solo el orquestador


# ---------------------------------------------------------------- revisor por id

def test_t17_reviewer_missing_id_is_major_and_retries(ctx_factory):
    reviewer = seq({"approved": True, "summary": "ok", "findings": [],
                    "traces": [{"id": "REQ-010", "verdict": "missing", "note": "no se valida"}]},
                   {"approved": True, "summary": "ok", "findings": [],
                    "traces": [{"id": "REQ-010", "verdict": "verified", "note": ""}]})
    ctx = ctx_factory({"planner": plan(traces=TRACE), "implementer": writer(), "reviewer": reviewer})
    ctx.db.create_task("TR17", "demo", "t", "REQ-010", "full")
    res = start(ctx, "TR17")
    assert res["status"] == "done" and res["values"]["retries"] == 1
    impl = [c for c in ctx.runner.calls if c.role == "implementer"]
    assert "REQ-010 no se ve cumplido en el diff. no se valida" in impl[1].prompt


def test_t18_verdicts_keep_the_best_part():
    merged = tr.merge_verdicts([[{"id": "req-1", "verdict": "missing", "note": "a"}],
                                [{"id": "REQ-1", "verdict": "verified", "note": "b"}, {"id": "REQ-2", "verdict": "partial",
                                                                                      "note": ""}],
                                [{"id": "REQ-3", "verdict": "nada"}]])
    assert merged == {"REQ-1": {"id": "REQ-1", "verdict": "verified", "note": "b"},
                      "REQ-2": {"id": "REQ-2", "verdict": "partial", "note": ""}}


# ---------------------------------------------------------------- evidencia [V]/[S] (autorreporte)

def test_t19_evidence_says_done_only_with_proof(ctx_factory, capsys):
    pl = plan(files=["nuevo.py", "tests/test_nuevo.py"],
              traces=[{"id": "REQ-010", "how": "code", "detail": ""}, {"id": "AC-001", "how": "test", "detail": ""},
                      {"id": "US-088", "how": "out_of_scope", "detail": "otro sprint"}])
    review = {"approved": True, "summary": "ok", "findings": [],
              "traces": [{"id": "REQ-010", "verdict": "verified", "note": ""},
                         {"id": "AC-001", "verdict": "partial", "note": "falta el caso vacío"}]}
    ctx = ctx_factory({"planner": pl, "implementer": writer(), "reviewer": review,
                       "tester": writer("tests/test_nuevo.py", "# AC-001\n")})
    ctx.db.create_task("TR19", "demo", "Evidencia", "REQ-010 AC-001 US-088", "full")
    res = start(ctx, "TR19")
    assert res["status"] == "done"
    ev = json.loads(open(res["values"]["evidence"].replace(".md", ".json"), encoding="utf-8").read())
    status = {r["id"]: r["status"] for r in ev["rows"]}
    assert status == {"REQ-010": "sí", "AC-001": "parcial", "US-088": "fuera de alcance"}
    assert cli.main(["--no-tui", "task", "report", "TR19"]) == 0
    out = capsys.readouterr().out
    assert "| AC-001 | test | `tests/test_nuevo.py` | partial: falta el caso vacío | parcial |" in out
    assert "[V]" in out and "[S]" in out


def test_t20_deferred_task_also_leaves_evidence(ctx_factory):
    ctx = ctx_factory({"planner": plan(traces=TRACE), "implementer": writer()}, components=comp(test=FAIL_CMD))
    ctx.db.create_task("TR20", "demo", "t", "REQ-010", "full")
    res = start(ctx, "TR20")
    assert res["status"] == "deferred"
    md = open(res["values"]["evidence"], encoding="utf-8").read()
    assert "| REQ-010 | code |" in md and "| no |" in md


def test_t21_report_before_closing_is_an_error(ctx_factory):
    ctx = ctx_factory()
    ctx.db.create_task("TR21", "demo", "t", "req", "full")
    assert cli.main(["--no-tui", "task", "report", "TR21"]) == 1


# ---------------------------------------------------------------- reglas de calidad en los prompts

def ui_profile(repo, **quality) -> ProjectProfile:
    return ProjectProfile(name="w", slug="w", root=str(repo), architecture="fullstack",
                          components=[Component(name="web", path="web", kind="frontend"),
                                      Component(name="api", path="api", kind="backend")],
                          quality=Quality(**quality))


def test_t22_neutral_defaults_impose_nothing_project_specific(repo):
    p = ui_profile(repo)
    e2e = prompts.system_prompt("e2e", p)
    assert "backend real" in e2e and "los tamaños de pantalla que el producto soporta" in e2e
    assert not any(f"{w}px" in e2e for w in (360, 768, 1440))
    impl = prompts.system_prompt("implementer", p)
    assert "el idioma que ya usa la interfaz del proyecto" in impl and "nombre accesible" in impl
    assert "nunca con un error interno" in impl and "4xx en HTTP" in impl and "backend real" not in impl
    rev = prompts.system_prompt("reviewer", p)
    assert "major" in rev and "error interno" in rev and "backend real" in rev
    assert "## Calidad exigida" not in prompts.system_prompt("planner", p)
    tester = prompts.system_prompt("tester", p)
    assert "`<ID>: …`" in tester and "terminan solas" in tester


def test_t23_quality_rules_follow_the_profile_and_the_project_type(repo):
    p = ui_profile(repo, real_backend_e2e=False, viewports=[320, 1280], ui_language="inglés")
    e2e = prompts.system_prompt("e2e", p)
    assert "backend real" not in e2e and "320px, 1280px" in e2e
    assert "en inglés" in prompts.system_prompt("implementer", p)
    lib = ProjectProfile(name="l", slug="l", root=str(repo), architecture="libreria",
                         components=[Component(name="lib", path=".", kind="libreria")])
    assert "## Calidad exigida" not in prompts.system_prompt("implementer", lib)
    front = ProjectProfile(name="f", slug="f", root=str(repo), architecture="monolito",
                           components=[Component(name="web", path=".", kind="frontend")])
    assert "backend real" not in prompts.system_prompt("e2e", front)  # sin backend propio no hay API que no simular
    cli_ = ProjectProfile(name="c", slug="c", root=str(repo), architecture="cli",
                          components=[Component(name="c", path=".", kind="cli")])
    rev = prompts.system_prompt("reviewer", cli_)
    assert "pantalla" not in rev and "backend real" not in rev and "error interno" not in rev


def test_t23b_profile_defaults_are_neutral():
    q, t = Quality(), Traceability()
    assert q.viewports == [] and q.ui_language == "" and t.prefixes == [] and t.test_prefixes == []
    assert Traceability(prefixes=["req-", " ac "]).prefixes == ["REQ", "AC"]
    with pytest.raises(Exception, match="prefijos"):
        Traceability(prefixes=["1X"])
    with pytest.raises(Exception, match="viewports"):
        Quality(viewports=[10])


def test_t24_schemas_require_traces():
    assert "traces" in prompts.PLAN_SCHEMA["required"] and "traces" in prompts.REVIEW_SCHEMA["required"]
    assert tuple(prompts.PLAN_SCHEMA["properties"]["traces"]["items"]["properties"]["how"]["enum"]) == tr.HOW


def test_t25_bad_id_pattern_is_rejected(repo):
    with pytest.raises(Exception, match="id_pattern"):
        ProjectProfile(name="x", slug="x", root=str(repo), architecture="otro", trace={"id_pattern": "("})
    with pytest.raises(Exception, match="advisory_checks"):
        Quality(advisory_checks=["deploy"])


@pytest.mark.parametrize("raw,expected", [
    ("QC-1", ("QC-1", "")),
    ("QC-1 RPC OBTENERIDENTIDAD sin token", ("QC-1", "RPC OBTENERIDENTIDAD sin token")),
    ("QC-1: RPC sin token", ("QC-1", "RPC sin token")),
    ("INV-P-35 — desborda a 360 px", ("INV-P-35", "desborda a 360 px")),
    ("T3-AC-CONTRASTE medido", ("T3-AC-CONTRASTE", "medido")),
    ("sin id pero con frase larga", ("sin id pero con frase larga", "")),
    ("DATOS DE LA BASE", ("DATOS DE LA BASE", "")),
])
def test_split_id_keeps_the_short_token(raw, expected):
    assert tr.split_id(raw) == expected


def test_plan_normalization_moves_the_criterion_text_to_detail():
    out = prompts.normalize_plan(plan(traces=[
        {"id": "qc-1 RPC en SESION.PROTO sin token", "how": "test", "detail": "cubre el proto"},
        {"id": "REQ-2", "how": "code", "detail": ""}]))
    assert out["traces"][0] == {"id": "QC-1", "how": "test",
                                "detail": "RPC en SESION.PROTO sin token — cubre el proto"}
    assert out["traces"][1]["id"] == "REQ-2"


def test_citation_check_accepts_the_short_token_for_a_long_stored_id(tmp_path):
    rel = "src/test/java/SesionTest.java"
    (tmp_path / rel).parent.mkdir(parents=True)
    (tmp_path / rel).write_text('@DisplayName("QC-1: sin token") void a() {}', encoding="utf-8")
    long_id = "QC-1 RPC OBTENERIDENTIDAD EN SESION.PROTO SIN TOKEN"
    found = tr.cited_in_tests(tmp_path, [long_id, "QC-10"], [rel])
    assert found[long_id] == [rel]
    assert found["QC-10"] == []


def test_gate_warns_when_the_plan_needs_an_e2e_the_profile_cannot_run(ctx_factory):
    pl = plan(files=["nuevo.py", "e2e/flujo.spec.ts"], traces=[{"id": "AC-9", "how": "e2e", "detail": ""}])
    ctx = ctx_factory({"planner": pl})
    ctx.db.create_task("W1", "demo", "t", "req", "supervised")
    res = start(ctx, "W1")
    assert any(w.startswith("verificación:") and "`e2e`" in w for w in res["gate"]["warnings"])
    assert any(e["kind"] == "plan_warning" for e in ctx.db.events("W1"))
