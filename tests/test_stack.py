"""Pila de pruebas e2e (ADR 0043): servicios en proceso y Docker, orden, reutilización, reinicio, secretos y artefactos."""
import socket
import sys
import time

import pytest
from conftest import make_profile, plan
from orquestador import stack
from orquestador.errors import OrqError
from orquestador.graph import resume, start
from orquestador.profile import (Commands, Component, Stack, StackFile, StackReady, StackService, load, save)

PY = f'"{sys.executable}"'


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def web(name, port, *, folder, **kw):
    """Servidor estático real: sirve `folder` (cwd del servicio) y marca que ya respondió."""
    return StackService(name=name, command=f"{PY} -m http.server {port} --bind 127.0.0.1", cwd=f"project:{folder}",
                        ready=StackReady(tcp=port, timeout_s=30), **kw)


@pytest.fixture
def profile(repo):
    (repo / "a").mkdir()
    (repo / "b").mkdir()
    p = make_profile(repo)
    yield p
    stack.down(p)


def test_services_come_up_in_dependency_order_and_up_is_idempotent(profile):
    p1, p2 = free_port(), free_port()
    # `front` se declara primero pero depende de `back`: sube después.
    profile.stack = Stack(services=[web("front", p2, folder="a", depends_on=["back"]), web("back", p1, folder="b")])
    seen = []
    assert stack.up(profile, profile.root_path, seen.append) == ["front", "back"]
    assert [m for m in seen if m.endswith("arrancando…")] == ["back: arrancando…", "front: arrancando…"]
    assert all(r["up"] for r in stack.status(profile))

    again = []
    stack.up(profile, profile.root_path, again.append)
    assert not [m for m in again if "arrancando" in m]  # nada se reinicia


def test_a_changed_spec_restarts_that_service_and_its_dependents_only(profile):
    p1, p2, p3 = free_port(), free_port(), free_port()
    base = [web("db", p1, folder="b"), web("api", p2, folder="b", depends_on=["db"]), web("solo", p3, folder="a")]
    profile.stack = Stack(services=base)
    stack.up(profile, profile.root_path)
    changed = [base[0].model_copy(update={"env": {"X": "2"}}), *base[1:]]
    profile.stack = Stack(services=changed)
    log = []
    stack.up(profile, profile.root_path, log.append)
    assert sorted(m.split(":")[0] for m in log if "arrancando" in m) == ["api", "db"]


def test_process_service_runs_in_the_task_checkout_not_the_project_one(repo, tmp_path):
    (repo / "web").mkdir()
    (repo / "web" / "marca.txt").write_text("proyecto", encoding="utf-8")
    task = tmp_path / "worktree"
    (task / "web").mkdir(parents=True)
    (task / "web" / "marca.txt").write_text("tarea", encoding="utf-8")
    p = make_profile(repo, components=[Component(name="web", path="web", kind="frontend", commands=Commands(test="x"))])
    port = free_port()
    p.stack = Stack(services=[StackService(name="web", command=f"{PY} -m http.server {port} --bind 127.0.0.1",
                                           cwd="component:web", ready=StackReady(http=f"http://localhost:{port}/marca.txt",
                                                                                  timeout_s=30))])
    try:
        stack.up(p, task)
        from urllib.request import urlopen
        assert urlopen(f"http://localhost:{port}/marca.txt", timeout=3).read() == b"tarea"
        stack.up(p, repo)  # otro checkout: el proceso se reinicia sirviendo ese
        assert urlopen(f"http://localhost:{port}/marca.txt", timeout=3).read() == b"proyecto"
    finally:
        stack.down(p)


def test_down_stops_everything_and_status_says_so(profile):
    port = free_port()
    profile.stack = Stack(services=[web("w", port, folder="a")])
    stack.up(profile, profile.root_path)
    stack.down(profile)
    assert stack.status(profile) == [{"service": "w", "kind": "process", "up": False}]


def test_a_service_that_dies_on_start_reports_its_log(profile):
    profile.stack = Stack(services=[StackService(name="roto", command=f'{PY} -c "print(\'boom-visible\'); raise SystemExit(3)"',
                                                 cwd="project:a", ready=StackReady(tcp=free_port(), timeout_s=20))])
    with pytest.raises(OrqError, match=r"(?s)roto terminó con código 3.*boom-visible"):
        stack.up(profile, profile.root_path)


def test_a_service_that_never_answers_times_out_with_a_clear_message(profile):
    profile.stack = Stack(services=[StackService(name="mudo", command=f'{PY} -c "import time; time.sleep(30)"',
                                                 cwd="project:a", ready=StackReady(tcp=free_port(), timeout_s=2))])
    with pytest.raises(OrqError, match="mudo no respondió en 2 s"):
        stack.up(profile, profile.root_path)


def test_secrets_are_generated_once_and_shared_between_services(profile):
    port = free_port()
    out = profile.root_path / "a" / "salida.txt"
    cmd = f'{PY} -c "open(r\'{out}\', \'w\').write(\'{{secret:clave}}|{{secret64:k}}|{{container:w}}\')"'
    profile.stack = Stack(services=[StackService(name="w", command=cmd, cwd="project:a", ready=StackReady(cmd=f'{PY} -c "import os,sys; sys.exit(0 if os.path.exists(r\'{out}\') else 1)"', timeout_s=20))])
    stack.up(profile, profile.root_path)
    first = out.read_text(encoding="utf-8")
    clave, k, nombre = first.split("|")
    assert len(clave) == 36 and len(k) == 44 and nombre == f"orq-{profile.slug}-w"
    stack.down(profile)
    out.unlink()
    stack.up(profile, profile.root_path)
    assert out.read_text(encoding="utf-8") == first  # el estado conserva los secretos entre corridas


def test_missing_artifact_is_built_by_prepare_and_used_in_the_command(profile):
    port = free_port()
    target = profile.root_path / "b"
    prep = f'{PY} -c "import pathlib; pathlib.Path(\'app.txt\').write_text(\'listo\')"'
    profile.stack = Stack(services=[StackService(
        name="w", command=f"{PY} -m http.server {port} --bind 127.0.0.1", cwd="project:b", prepare=prep, artifact="app.txt",
        env={"ARTEFACTO": "{artifact:w}"}, ready=StackReady(tcp=port, timeout_s=30))])
    log = []
    stack.up(profile, profile.root_path, log.append)
    assert (target / "app.txt").read_text() == "listo" and any("construyendo" in m for m in log)


def test_artifact_without_prepare_is_an_error(profile):
    profile.stack = Stack(services=[web("w", free_port(), folder="b", artifact="no-existe.bin")])
    with pytest.raises(OrqError, match="no hay `prepare`"):
        stack.up(profile, profile.root_path)


def test_after_up_runs_once_per_creation(profile):
    port = free_port()
    marker = profile.root_path / "a" / "cuenta.txt"
    hook = f'{PY} -c "open(r\'{marker}\', \'a\').write(\'x\')"'
    profile.stack = Stack(services=[web("w", port, folder="a", after_up=hook)])
    stack.up(profile, profile.root_path)
    stack.up(profile, profile.root_path)
    assert marker.read_text() == "x"


def test_files_are_copied_with_replacements_and_exposed_as_markers(profile):
    (profile.root_path / "cfg.yaml").write_text("host: 127.0.0.1\n", encoding="utf-8")
    profile.stack = Stack(files=[StackFile(name="cfg.yaml", src="cfg.yaml", replace=[("127.0.0.1", "otro.host")])],
                          services=[])
    ctx = stack._Ctx(profile, profile.root_path, {}, lambda m: None)
    stack._render_files(ctx)
    assert ctx.files["cfg.yaml"].read_text(encoding="utf-8") == "host: otro.host\n"
    profile.stack.files[0].replace = [("no está", "x")]
    with pytest.raises(OrqError, match="ya no encuentro"):
        stack._render_files(ctx)


@pytest.mark.parametrize("services,msg", [
    ([StackService(name="a", command="x", depends_on=["b"]), StackService(name="b", command="x", depends_on=["a"])], "ciclo"),
    ([StackService(name="a", command="x", depends_on=["fantasma"])], "no existe"),
])
def test_bad_dependencies_are_explained(profile, services, msg):
    profile.stack = Stack(services=services)
    with pytest.raises(OrqError, match=msg):
        stack._order(profile.stack.services)


def test_profile_validation_rejects_incomplete_services():
    with pytest.raises(ValueError, match="necesita `image`"):
        StackService(name="db", kind="docker")
    with pytest.raises(ValueError, match="necesita `command`"):
        StackService(name="web")
    with pytest.raises(ValueError, match="mismo nombre"):
        Stack(services=[StackService(name="a", command="x"), StackService(name="a", command="y")])


def test_the_stack_round_trips_through_the_toml_profile(repo):
    p = make_profile(repo)
    p.stack = Stack(stop="after_checks",
                    files=[StackFile(name="e.yaml", src="e.yaml", replace=[("a", "b")])],
                    services=[StackService(name="db", kind="docker", image="postgres:16", ports=["5432:5432"],
                                           env={"A": "{secret:p}"}, ready=StackReady(cmd="true", timeout_s=5))])
    save(p)
    back = load(__import__("orquestador.paths", fromlist=["paths"]).profile_path(p.slug))
    assert back.stack == p.stack


class FakeDocker:
    """Sustituye `docker` para probar el contrato sin contenedores reales."""

    def __init__(self):
        self.calls, self.running = [], {}

    def __call__(self, *args):
        self.calls.append(args)
        if args[0] == "info":
            return True, "ok"
        if args[0] == "inspect":
            spec = self.running.get(args[-1])
            return (True, f"true {spec}") if spec else (False, "no such container")
        if args[0] == "rm":
            self.running.pop(args[-1], None)
            return True, ""
        if args[0] == "run":
            self.running[args[args.index("--name") + 1]] = args[args.index("--label") + 1].split("=", 1)[1]
            return True, "id"
        return True, ""


def test_docker_service_is_created_reused_and_recreated_when_its_spec_changes(profile, monkeypatch):
    fake = FakeDocker()
    monkeypatch.setattr(stack, "_docker", fake)
    port = free_port()
    svc = StackService(name="db", kind="docker", image="postgres:16", ports=[f"{port}:5432"],
                       env={"POSTGRES_PASSWORD": "{secret:pw}"}, ready=StackReady(cmd=f'{PY} -c "pass"', timeout_s=5))
    profile.stack = Stack(services=[svc])
    stack.up(profile, profile.root_path)
    run = next(c for c in fake.calls if c[0] == "run")
    assert f"127.0.0.1:{port}:5432" in run and "host.docker.internal:host-gateway" in run and run[-1] == "postgres:16"
    assert not any("{secret" in a for a in run)
    n = sum(c[0] == "run" for c in fake.calls)
    stack.up(profile, profile.root_path)
    assert sum(c[0] == "run" for c in fake.calls) == n  # misma especificación: se reutiliza
    profile.stack = Stack(services=[svc.model_copy(update={"image": "postgres:17"})])
    stack.up(profile, profile.root_path)
    assert sum(c[0] == "run" for c in fake.calls) == n + 1
    stack.down(profile)
    assert not fake.running


def test_docker_not_running_is_a_clear_error(profile, monkeypatch):
    monkeypatch.setattr(stack, "_docker", lambda *a: (False, "daemon"))
    profile.stack = Stack(services=[StackService(name="db", kind="docker", image="x")])
    with pytest.raises(OrqError, match="Docker no responde"):
        stack.up(profile, profile.root_path)


# ---------------------------------------------------------------- integración con el grafo

E2E_OK = f'{PY} -c "print(\'1 passed\')"'


def _with_stack(ctx_factory, services, stop="never", e2e=E2E_OK):
    comps = [Component(name="app", path=".", kind="backend", commands=Commands(test=E2E_OK, e2e=e2e))]
    ctx = ctx_factory({"planner": plan(files=["nuevo.py"])}, components=comps)
    ctx.profile.stack = Stack(services=services, stop=stop)
    return ctx


def test_checks_bring_the_stack_up_before_the_e2e_and_down_after_when_asked(ctx_factory, tmp_path):
    port = free_port()
    seen = tmp_path / "visto.txt"
    # El e2e comprueba que el servicio ya responde cuando corre.
    probe = f'{PY} -c "import socket; socket.create_connection((\'localhost\', {port}), 2); open(r\'{seen}\', \'w\').write(\'si\')"'
    ctx = _with_stack(ctx_factory, [web("w", port, folder=".")], stop="after_checks", e2e=probe)
    ctx.db.create_task("S1", "demo", "t", "req", "full")
    res = start(ctx, "S1")
    try:
        assert seen.read_text() == "si"
        assert res["status"] == "done", res.get("values", {}).get("detail")
        assert not stack.status(ctx.profile)[0]["up"]  # stop = after_checks
    finally:
        stack.down(ctx.profile)


def test_a_stack_that_cannot_start_pauses_the_task_instead_of_failing_the_code(ctx_factory):
    bad = StackService(name="roto", command=f'{PY} -c "raise SystemExit(2)"', ready=StackReady(tcp=free_port(), timeout_s=10))
    ctx = _with_stack(ctx_factory, [bad])
    ctx.db.create_task("S2", "demo", "t", "req", "full")
    with pytest.raises(OrqError, match="la pila de pruebas no levantó"):
        start(ctx, "S2")
    assert any(e["kind"] == "checks_paused" for e in ctx.db.events("S2"))


def test_without_e2e_command_the_stack_is_not_started(ctx_factory):
    port = free_port()
    ctx = _with_stack(ctx_factory, [web("w", port, folder=".")], e2e=None)
    ctx.db.create_task("S3", "demo", "t", "req", "full")
    res = start(ctx, "S3")
    assert res["status"] == "done"
    assert not stack.status(ctx.profile)[0]["up"]
