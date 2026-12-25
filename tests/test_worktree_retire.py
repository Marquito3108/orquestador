"""Al terminar o cancelar, el worktree se retira. Mientras la tarea puede reanudarse, se conserva."""
import os
import subprocess

import pytest
from conftest import git, plan, writer

from orquestador import paths
from orquestador.graph import resume, start
from orquestador.profile import Commands, Component, Workspace


def approve(res):
    return {"decision": "approve", "hash": res["gate"]["hash"][:8], "by": "persona"}


def tree(task_id: str):
    return paths.worktrees_dir("demo") / task_id


def branches(repo, task_id: str) -> str:
    return git(repo, "branch", "--list", f"orq/{task_id}")


def test_done_retires_the_worktree_and_keeps_the_branch(ctx_factory, repo):
    ctx = ctx_factory({"planner": plan(), "implementer": writer()})
    ctx.db.create_task("W1", "demo", "t", "req", "full")
    res = start(ctx, "W1")
    assert res["status"] == "done"
    assert not tree("W1").exists()
    assert "nuevo.py" in git(repo, "ls-tree", "-r", "--name-only", "orq/W1")
    assert "orq/W1" in branches(repo, "W1")
    assert "worktree retirado" in ctx.db.task("W1")["detail"]


def test_merged_close_retires_after_the_merge(ctx_factory, repo):
    ctx = ctx_factory({"planner": plan(), "implementer": writer()},
                      workspace=Workspace(isolation="worktree", base_branch="main", merge_on_close=True))
    ctx.db.create_task("W2", "demo", "t", "req", "full")
    res = start(ctx, "W2")
    assert res["status"] == "done"
    assert "nuevo.py" in git(repo, "ls-tree", "-r", "--name-only", "main")
    assert not tree("W2").exists()


def test_failed_and_deferred_keep_the_worktree(ctx_factory, repo):
    def boom(call):
        (call.cwd / "parcial.py").write_text("x = 1\n", encoding="utf-8")
        from orquestador.errors import OrqError
        raise OrqError("implementer: corte")

    failed = ctx_factory({"planner": plan(), "implementer": boom})
    failed.db.create_task("W3", "demo", "t", "req", "full")
    with pytest.raises(Exception):
        start(failed, "W3")
    assert failed.db.task("W3")["status"] == "failed"
    assert (tree("W3") / "parcial.py").is_file()

    deferred = ctx_factory({"planner": plan(), "implementer": writer(),
                            "reviewer": {"approved": False, "summary": "no", "findings": []}})
    deferred.db.create_task("W4", "demo", "t", "req", "full")
    assert start(deferred, "W4")["status"] == "deferred"
    assert (tree("W4") / "nuevo.py").is_file()


def test_waiting_gate_and_rejected_close_keep_the_worktree(ctx_factory, repo):
    ctx = ctx_factory({"planner": plan(), "implementer": writer()})
    ctx.db.create_task("W5", "demo", "t", "req", "supervised")
    res = start(ctx, "W5")
    res = resume(ctx, "W5", approve(res))
    assert res["status"] == "waiting_gate" and res["gate"]["gate"] == "CIERRE"
    assert tree("W5").is_dir()
    res = resume(ctx, "W5", {"decision": "reject", "hash": "", "by": "persona", "reason": "no"})
    assert res["status"] == "rejected"
    assert (tree("W5") / "nuevo.py").is_file()


@pytest.mark.parametrize("discard", [False, True])
def test_cancel_only_discards_a_dirty_worktree_when_explicit(ctx_factory, repo, discard):
    ctx = ctx_factory({"planner": plan(), "implementer": writer(),
                       "reviewer": {"approved": False, "summary": "no", "findings": []}})
    ctx.db.create_task("W6", "demo", "t", "req", "full")
    assert start(ctx, "W6")["status"] == "deferred"
    assert tree("W6").is_dir()
    from orquestador.cli import main
    flags = ["--discard-worktree"] if discard else []
    assert main(["task", "cancel", "W6", "--reason", "ya no sigue", *flags]) == 0
    assert ctx.db.task("W6")["status"] == "aborted"
    assert tree("W6").exists() is not discard
    if not discard:
        assert (tree("W6") / "nuevo.py").is_file()
    assert "orq/W6" in branches(repo, "W6")


def test_cancel_retires_a_clean_checkout_without_discard(ctx_factory):
    from orquestador import workspace
    from orquestador.cli import main

    ctx = ctx_factory()
    ctx.db.create_task("W-clean", "demo", "t", "req", "full")
    workspace.isolate(ctx.profile, "W-clean", ["app.py"])
    assert main(["task", "cancel", "W-clean", "--reason", "ya no sigue"]) == 0
    assert not tree("W-clean").exists()


def test_retire_unlinks_node_modules_without_touching_the_project(ctx_factory, repo):
    principal = repo / "node_modules"
    principal.mkdir()
    canary = principal / "canary.txt"
    canary.write_text("intacto\n", encoding="utf-8")

    def impl(call):
        linked = call.cwd / "node_modules"
        assert linked.exists()
        (call.cwd / "nuevo.py").write_text("x = 1\n", encoding="utf-8")
        return {"summary": "ok", "files": ["nuevo.py"]}

    ctx = ctx_factory({"planner": plan(), "implementer": impl})
    ctx.db.create_task("W7", "demo", "t", "req", "full")
    assert start(ctx, "W7")["status"] == "done"
    assert not tree("W7").exists()
    assert canary.read_text(encoding="utf-8") == "intacto\n"


def test_retire_removes_a_real_node_modules_copy(ctx_factory, repo):
    principal = repo / "node_modules"
    principal.mkdir()
    (principal / "canary.txt").write_text("intacto\n", encoding="utf-8")

    def impl(call):
        linked = call.cwd / "node_modules"
        if linked.exists():
            if os.name == "nt":
                os.rmdir(linked)
            else:
                linked.unlink()
        linked.mkdir()
        (linked / "copia.txt").write_text("del worktree\n", encoding="utf-8")
        (call.cwd / "nuevo.py").write_text("x = 1\n", encoding="utf-8")
        return {"summary": "ok", "files": ["nuevo.py"]}

    ctx = ctx_factory({"planner": plan(), "implementer": impl})
    ctx.db.create_task("W8", "demo", "t", "req", "full")
    assert start(ctx, "W8")["status"] == "done"
    assert not tree("W8").exists()
    assert (principal / "canary.txt").read_text(encoding="utf-8") == "intacto\n"
    assert not (principal / "copia.txt").exists()


def test_multi_repo_retires_each_component_worktree(ctx_factory, tmp_path):
    root = tmp_path / "plataforma"
    for name in ("svc-a", "svc-b"):
        folder = root / name
        folder.mkdir(parents=True)
        (folder / "main.py").write_text("x = 1\n", encoding="utf-8")
        git(folder, "init", "-q", "-b", "dev")
        git(folder, "add", "-A")
        git(folder, "commit", "-q", "-m", "inicio")
    comps = [Component(name=n, path=n, kind="backend", languages=["python"], repo=True,
                       commands=Commands(test='python -c "print(1)"')) for n in ("svc-a", "svc-b")]
    ctx = ctx_factory({"planner": plan(files=["svc-a/nuevo.py"]), "implementer": writer("svc-a/nuevo.py")},
                      root=root, components=comps, workspace=Workspace(isolation="multi_repo"))
    ctx.db.create_task("W9", "demo", "t", "req", "full")
    res = start(ctx, "W9")
    assert res["status"] == "done", res["values"].get("detail")
    assert not tree("W9").exists()
    listed = subprocess.run(["git", "worktree", "list"], cwd=root / "svc-a", capture_output=True, text=True)
    assert "W9" not in listed.stdout
    assert "nuevo.py" in git(root / "svc-a", "ls-tree", "-r", "--name-only", "orq/W9")
