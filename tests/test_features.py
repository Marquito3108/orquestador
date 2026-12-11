"""Sin tope de archivos, subida de cambios, multi-repo, Jira y TUI."""
import subprocess

import pytest
from conftest import OK_CMD, git, plan, writer
from fake_jira import FakeJira
from rich.console import Console

from orquestador import tui
from orquestador import workspace as ws
from orquestador.errors import ConfigError
from orquestador.graph import autopilot, resume, start
from orquestador.init import DefaultsAsker, run_init
from orquestador.intake import take
from orquestador.jira import JiraClient, adf_to_text
from orquestador.profile import Commands, Component, Jira, Workspace


def approve(res):
    return {"decision": "approve", "hash": res["gate"]["hash"][:8], "by": "persona"}


def refs(repo, pattern="orq/*"):
    return subprocess.run(["git", "for-each-ref", "--format=%(refname:short)", f"refs/heads/{pattern}"], cwd=repo,
                          capture_output=True, text=True).stdout.split()


# ---------------------------------------------------------------- sin tope de archivos

def many_files(n):
    def impl(call):
        for i in range(n):
            d = call.cwd / "gen" / f"m{i // 50}"
            d.mkdir(parents=True, exist_ok=True)
            (d / f"f{i}.py").write_text(f"VALOR_{i} = {i}\n" * 40, encoding="utf-8")
        return {"summary": f"{n} archivos", "files": []}
    return impl


def test_hundreds_of_files_are_reviewed_in_parts(ctx_factory, repo, monkeypatch):
    monkeypatch.setattr(ws, "REVIEW_BATCH_CHARS", 60_000)
    files = [f"gen/m{i // 50}/f{i}.py" for i in range(400)]
    ctx = ctx_factory({"planner": plan(files=files), "implementer": many_files(400)})
    ctx.db.create_task("BIG", "demo", "Generar 400", "req", "full")
    res = start(ctx, "BIG")
    assert res["status"] == "done", res["values"].get("detail")
    review = res["values"]["review"]
    assert review["files"] == 400 and review["parts"] > 1
    assert sum(1 for c in ctx.runner.calls if c.role == "reviewer") == review["parts"]
    tree = subprocess.run(["git", "ls-tree", "-r", "--name-only", "orq/BIG"], cwd=repo, capture_output=True, text=True)
    assert len([f for f in tree.stdout.split() if f.startswith("gen/")]) == 400


def test_huge_single_file_is_clipped_not_rejected(ctx_factory, monkeypatch):
    monkeypatch.setattr(ws, "FILE_DIFF_CHARS", 2_000)
    ctx = ctx_factory({"planner": plan(files=["big.txt"]), "implementer": writer("big.txt", "x" * 50_000)})
    ctx.db.create_task("HUGE", "demo", "t", "req", "full")
    res = start(ctx, "HUGE")
    assert res["status"] == "done" and res["values"]["review"]["clipped"] == ["big.txt"]
    assert any(r["kind"] == "decision" and "Revisar a mano" in r["title"] for r in ctx.db.backlog("demo"))


def test_build_artifacts_never_count_as_changes(ctx_factory, repo):
    def impl(call):
        writer()(call)
        (call.cwd / "__pycache__").mkdir()
        (call.cwd / "__pycache__" / "nuevo.cpython-313.pyc").write_bytes(b"\x00")
        return {"summary": "ok", "files": ["nuevo.py"]}

    ctx = ctx_factory({"planner": plan(), "implementer": impl})
    ctx.db.create_task("ART", "demo", "t", "req", "full")
    res = start(ctx, "ART")
    assert res["status"] == "done" and res["values"]["changed"] == ["nuevo.py"]
    tree = subprocess.run(["git", "ls-tree", "-r", "--name-only", "orq/ART"], cwd=repo, capture_output=True, text=True)
    assert "nuevo.py" in tree.stdout.split() and "__pycache__" not in tree.stdout


# ---------------------------------------------------------------- subir cambios

@pytest.fixture
def remote(repo, tmp_path):
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    git(repo, "remote", "add", "origin", str(bare))
    return bare


def test_push_in_full_when_allowed(ctx_factory, remote):
    ctx = ctx_factory({"planner": plan(), "implementer": writer()}, git="push_branch", push_modes=["full"],
                      workspace=Workspace(isolation="worktree", base_branch="main", remote="origin"))
    ctx.db.create_task("P1", "demo", "t", "req", "full")
    res = start(ctx, "P1")
    assert res["status"] == "done" and res["values"]["pushed"] == [".:orq/P1"]
    assert refs(remote) == ["orq/P1"]
    assert refs(remote, "main") == []  # nunca la rama base


def test_no_push_in_modes_not_listed(ctx_factory, remote):
    ctx = ctx_factory({"planner": plan(), "implementer": writer()}, git="push_branch", push_modes=["full"],
                      workspace=Workspace(isolation="worktree", base_branch="main", remote="origin"))
    ctx.db.create_task("P2", "demo", "t", "req", "supervised")
    res = start(ctx, "P2")
    res = resume(ctx, "P2", approve(res))
    assert res["gate"]["push"] is False
    res = resume(ctx, "P2", approve(res))
    assert res["status"] == "done" and not res["values"]["pushed"] and refs(remote) == []


def test_local_commit_never_pushes(ctx_factory, remote):
    ctx = ctx_factory({"planner": plan(), "implementer": writer()}, git="local_commit",
                      workspace=Workspace(isolation="worktree", base_branch="main", remote="origin"))
    ctx.db.create_task("P3", "demo", "t", "req", "full")
    assert start(ctx, "P3")["status"] == "done" and refs(remote) == []


# ---------------------------------------------------------------- multi-repo

@pytest.fixture
def multi(tmp_path):
    root = tmp_path / "plataforma"
    for name in ("svc-a", "svc-b"):
        d = root / name
        d.mkdir(parents=True)
        (d / "main.py").write_text("x = 1\n", encoding="utf-8")
        git(d, "init", "-q", "-b", "dev")
        git(d, "add", "-A")
        git(d, "commit", "-q", "-m", "inicio")
    return root


def comps():
    return [Component(name=n, path=n, kind="backend", languages=["python"], repo=True, commands=Commands(test=OK_CMD))
            for n in ("svc-a", "svc-b")]


def test_multi_repo_only_touched_components(ctx_factory, multi):
    ctx = ctx_factory({"planner": plan(files=["svc-a/nuevo.py"]), "implementer": writer("svc-a/nuevo.py")},
                      root=multi, components=comps(), workspace=Workspace(isolation="multi_repo"))
    ctx.db.create_task("M1", "demo", "t", "req", "full")
    res = start(ctx, "M1")
    assert res["status"] == "done", res["values"].get("detail")
    assert [c["repo"] for c in res["values"]["commits"]] == ["svc-a"]
    assert refs(multi / "svc-a") == ["orq/M1"] and refs(multi / "svc-b") == []
    assert len(res["values"]["checks"]) == 1  # solo se prueban los componentes de la tarea


def test_multi_repo_plan_outside_repos_fails(ctx_factory, multi):
    ctx = ctx_factory({"planner": plan(files=["README.md"])}, root=multi, components=comps(),
                      workspace=Workspace(isolation="multi_repo"))
    ctx.db.create_task("M2", "demo", "t", "req", "full")
    with pytest.raises(Exception, match="fuera de los repos"):
        start(ctx, "M2")
    assert ctx.db.task("M2")["status"] == "failed"


def test_detect_multi_repo(multi):
    from orquestador.detect import detect
    (multi / "svc-a" / "pyproject.toml").write_text('[project]\nname="svc-a"\n', encoding="utf-8")
    (multi / "svc-b" / "pyproject.toml").write_text('[project]\nname="svc-b"\n', encoding="utf-8")
    det = detect(multi)
    assert det.multi_repo and all(c.repo for c in det.components)


# ---------------------------------------------------------------- Jira

@pytest.fixture
def jira(monkeypatch):
    fake = FakeJira()
    monkeypatch.setenv("JIRA_API_TOKEN", "tok")
    yield fake
    fake.close()


def jcfg(fake, **kw):
    base = dict(enabled=True, host="demo.atlassian.net", email="me@x.com", base_url=fake.url, project_keys=["ORQ"])
    base.update(kw)
    return Jira(**base)


def test_jira_take_and_adf(jira, ctx_factory):
    jira.add("ORQ-1", "Login con Google")
    ctx = ctx_factory(jira=jcfg(jira))
    client = JiraClient(ctx.profile.jira)
    assert client.myself() == "Marco"
    tid = take(ctx.db, ctx.profile, client, "ORQ-1", "verify")
    row = ctx.db.task(tid)
    assert tid == "ORQ-1" and row["jira_key"] == "ORQ-1"
    assert "Login con Google" in row["requirement"] and "- criterio 1" in row["requirement"]
    with pytest.raises(Exception, match="ya está en curso"):
        take(ctx.db, ctx.profile, client, "ORQ-1", "verify")


def test_jira_inbox_scopes_project(jira):
    JiraClient(jcfg(jira)).search()
    assert jira.searches[-1].startswith("project in (ORQ) AND (")


def test_jira_token_never_stored(jira, monkeypatch):
    monkeypatch.delenv("JIRA_API_TOKEN")
    with pytest.raises(ConfigError, match="JIRA_API_TOKEN"):
        JiraClient(jcfg(jira))


def test_full_autopilot_pulls_labeled_tickets_and_reports(jira, ctx_factory):
    jira.add("ORQ-7", "Auto", labels=["orq"])
    jira.add("ORQ-8", "Sin etiqueta")
    ctx = ctx_factory({"planner": plan(), "implementer": writer()},
                      jira=jcfg(jira, auto_label="orq", write="comment_transition", done_transition="En revisión"))
    ran = autopilot(ctx)
    assert [t for t, _ in ran] == ["ORQ-7"] and ran[0][1]["status"] == "done"
    assert [k for k, _ in jira.comments] == ["ORQ-7"] and jira.transitions == [("ORQ-7", "31")]


def test_jira_read_only_never_writes(jira, ctx_factory):
    jira.add("ORQ-9", "Solo leer", labels=["orq"])
    ctx = ctx_factory({"planner": plan(), "implementer": writer()}, jira=jcfg(jira, auto_label="orq", write="read"))
    autopilot(ctx)
    assert jira.comments == [] and jira.transitions == []


def test_adf_to_text():
    doc = {"type": "doc", "content": [{"type": "heading", "content": [{"type": "text", "text": "T"}]},
                                      {"type": "codeBlock", "content": [{"type": "text", "text": "x=1"}]}]}
    assert adf_to_text(doc) == "T\n\n```\nx=1\n```\n\n"


# ---------------------------------------------------------------- init: push, Jira, TUI

def test_init_asks_push_jira_and_tui(repo, jira):
    git(repo, "remote", "add", "origin", "https://example.com/x.git")
    ask = DefaultsAsker({"¿El orquestador puede SUBIR cambios": True, "¿En qué modos sube?": "full",
                         "¿Conectar Jira a este proyecto?": True, "Sitio de Jira": "demo.atlassian.net",
                         "Correo de la cuenta": "me@x.com", "Claves de proyecto": "orq, web",
                         "¿Qué puede hacer el orquestador en Jira?": "comment", "¿Probar la conexión": False,
                         "¿Abrir el TUI": False, "Motor de agentes": "fake"})
    p = run_init(repo, ask, Console(quiet=True))
    assert p.permissions.git == "push_branch" and p.permissions.push_modes == ["full"]
    assert p.workspace.remote == "origin"
    assert p.jira.enabled and p.jira.project_keys == ["ORQ", "WEB"] and p.jira.write == "comment"
    assert tui.settings()["tui_autostart"] is False


def test_init_defaults_do_not_push(repo):
    p = run_init(repo, DefaultsAsker(), Console(quiet=True))
    assert p.permissions.git == "local_commit" and not p.jira.enabled


# ---------------------------------------------------------------- TUI

def test_tui_renders_tasks_gates_backlog(ctx_factory):
    ctx = ctx_factory({"planner": plan(risk="high")})
    ctx.db.create_task("G1", "demo", "t", "req", "full")
    start(ctx, "G1")
    snap = tui.snapshot()
    assert [t["id"] for t in snap["gates"]] == ["G1"] and snap["backlog"][0]["kind"] == "critical"
    out = Console(record=True, width=160)
    out.print(tui.render(snap))
    text = out.export_text()
    assert "GATE-PLAN CRÍTICO" in text and "Backlog abierto (1)" in text and "orq gate approve G1" in text


def test_agent_cost_reaches_the_task_and_the_tui(ctx_factory):
    from orquestador.runner import AgentResult

    def planner(call):
        return AgentResult(output=plan(), cost_usd=0.1)

    def impl(call):
        writer()(call)
        return AgentResult(output={"summary": "ok", "files": ["nuevo.py"]}, cost_usd=0.2)

    ctx = ctx_factory({"planner": planner, "implementer": impl})
    ctx.db.create_task("PAY", "demo", "t", "req", "full")
    res = start(ctx, "PAY")
    assert res["status"] == "done"
    assert ctx.db.task("PAY")["cost_usd"] == pytest.approx(0.3)
    out = Console(record=True, width=180)
    out.print(tui.render(tui.snapshot()))
    text = out.export_text()
    assert "gasto $0.3000" in text and "$0.3000" in text


def test_tui_shows_the_parent_of_a_derived_task(ctx_factory):
    ctx = ctx_factory()
    ctx.db.create_task("P1", "demo", "Padre", "req padre", "full")
    ctx.db.create_task("H1", "demo", "Hija", "req hija", "full", parent="P1")
    out = Console(record=True, width=180)
    out.print(tui.render(tui.snapshot()))
    line = next(ln for ln in out.export_text().splitlines() if "H1" in ln)
    assert "P1" in line


def test_tui_autostart_rules(monkeypatch):
    assert tui.ensure_running({"ORQ_NO_TUI": "1"}) == "desactivado"
    tui.save_settings(tui_autostart=False)
    assert tui.ensure_running({}) == "desactivado"
    tui.save_settings(tui_autostart=True)
    launched = []
    monkeypatch.setattr(tui.subprocess, "Popen", lambda cmd, **kw: launched.append((cmd, kw)))
    assert tui.ensure_running({}) == "abierto" and launched
    cmd, kw = launched[0]
    # La terminal nueva no hereda el entorno: ORQ_HOME viaja como argumento, y sin redirigir stdio.
    assert cmd[-4:] == ["orquestador", "tui", "--home", str(tui.paths.home())]
    if __import__("os").name == "nt":
        assert "stdout" not in kw
    (tui.paths.home() / tui.PID_FILE).write_text(str(__import__("os").getpid()))
    assert tui.ensure_running({}) == "ya abierto"


def test_tui_fits_terminal_height(ctx_factory):
    for i in range(30):
        ctx_factory({}).db.create_task(f"T{i}", "demo", f"tarea {i}", "req\ncon saltos", "verify")
    out = Console(record=True, width=80, height=25)
    out.print(tui.render(tui.snapshot(), height=25))
    lines = out.export_text().rstrip("\n").split("\n")
    tasks = next(ln for ln in lines if "Tareas (" in ln)
    assert len(lines) < 25 and " de 30)" in tasks


def test_tui_colors_each_status(ctx_factory):
    ctx = ctx_factory()
    ctx.db.create_task("RUN", "demo", "en curso", "req", "full")
    ctx.db.set_status("RUN", "running", "va")
    ctx.db.create_task("OK", "demo", "hecha", "req", "full")
    ctx.db.set_status("OK", "done", "listo")
    ctx.db.create_task("BAD", "demo", "fallo", "req", "full")
    ctx.db.set_status("BAD", "failed", "error")
    ctx.db.add_backlog("demo", "BAD", "critical", "revisar")
    table = tui.render(tui.snapshot()).renderables[2].renderable
    by_id = {table.columns[0]._cells[i]: str(row.style) for i, row in enumerate(table.rows)}
    assert by_id["RUN"] == "cyan" and by_id["OK"] == "green" and by_id["BAD"] == "red"


def test_claude_runner_is_isolated_from_user_config(tmp_path):
    from orquestador.permissions import ToolGrant
    from orquestador.runner import AgentCall, ClaudeRunner
    call = AgentCall("planner", "p", "s", tmp_path, ToolGrant(), "sonnet", {"type": "object"})
    argv = ClaudeRunner("claude").argv(call, tmp_path / "sys.md")
    assert argv[argv.index("--setting-sources") + 1] == "project"
    assert "--strict-mcp-config" in argv and "--disable-slash-commands" in argv
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
