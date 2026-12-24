import json
import subprocess
import sys
from pathlib import Path

import pytest

from orquestador.db import Db
from orquestador.graph import Ctx
from orquestador.profile import Commands, Component, Gates, Permissions, ProjectProfile, Workspace, save
from orquestador.runner import FakeRunner


@pytest.fixture(autouse=True)
def orq_home(tmp_path, monkeypatch):
    home = tmp_path / "orq-home"
    monkeypatch.setenv("ORQ_HOME", str(home))
    monkeypatch.setenv("ORQ_ADR_DIR", str(tmp_path / "orq-adr"))
    monkeypatch.setenv("ORQ_NO_TUI", "1")
    return home


@pytest.fixture(autouse=True)
def stub_code_graph_network(monkeypatch):
    """El init no baja Graphify en cada prueba; los tests de code_graph reactivan sync/ensure si hace falta."""
    monkeypatch.setattr("orquestador.code_graph.ensure_tool", lambda: Path(sys.executable))
    monkeypatch.setattr(
        "orquestador.code_graph.sync",
        lambda profile, force=False: {
            "nodes": 0, "edges": 0, "path": "", "skipped": not profile.code_graph.enabled, "cached": False,
        },
    )
    monkeypatch.setattr("orquestador.init.code_graph.ensure_tool", lambda: Path(sys.executable))
    monkeypatch.setattr(
        "orquestador.init.code_graph.sync",
        lambda profile, force=False: {
            "nodes": 0, "edges": 0, "path": "", "skipped": not profile.code_graph.enabled, "cached": False,
        },
    )


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path) -> Path:
    root = tmp_path / "proyecto"
    root.mkdir()
    (root / "app.py").write_text("print('hola')\n", encoding="utf-8")
    (root / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "inicio")
    return root


OK_CMD = f'"{sys.executable}" -c "print(1)"'


def make_profile(root: Path, workspace: Workspace | None = None, components=None, jira=None, **perm) -> ProjectProfile:
    p = ProjectProfile(
        name="demo", slug="demo", root=str(root), architecture="monolito", languages=["python"],
        components=components or [Component(name="app", path=".", kind="backend", languages=["python"],
                                            commands=Commands(test=OK_CMD))],
        permissions=Permissions(profile="equilibrado", secret_paths=[".env", "**/*.pem"],
                                protected_paths=[".git/**", "**/poetry.lock"], allowed_commands=[OK_CMD], **perm),
        gates=Gates(max_retries=1, max_auto_tasks=5),
        workspace=workspace or Workspace(isolation="worktree", base_branch="main"),
        **({"jira": jira} if jira else {}))
    save(p)
    return p


@pytest.fixture
def ctx_factory(repo):
    dbs = []

    def make(scripts=None, root=None, jira_factory=None, **kw):
        db = Db()
        dbs.append(db)
        workspace = kw.pop("workspace", None)
        profile = make_profile(root or repo, workspace=workspace, **kw)
        db.upsert_project(profile.slug, profile.name, profile.root, "x")
        ctx = Ctx(profile, FakeRunner(scripts or {}), db)
        if jira_factory:
            ctx.jira_factory = jira_factory
        return ctx

    yield make
    for db in dbs:
        db.close()


def plan(**kw) -> dict:
    base = {"summary": "s", "steps": ["paso"], "files": ["nuevo.py"], "risk": "low", "questions": [], "assumptions": [],
            "followups": [], "adr": {"needed": False, "title": "", "context": "", "decision": "", "consequences": ""}}
    base.update(kw)
    return base


def writer(name: str = "nuevo.py", text: str = "x = 1\n"):
    def impl(call):
        (call.cwd / name).parent.mkdir(parents=True, exist_ok=True)
        (call.cwd / name).write_text(text, encoding="utf-8")
        return {"summary": "ok", "files": [name]}
    return impl


def dump(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)
