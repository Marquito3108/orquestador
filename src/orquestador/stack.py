"""Pila de pruebas (ADR 0043): levanta lo que las e2e necesitan (BD, proxies, backend, frontend) a partir de `[stack]` del perfil.

Nada aquí sabe de un proyecto: los servicios, sus puertos, esperas y secretos salen del perfil. Un servicio es un
contenedor Docker o un proceso desacoplado (su salida va a un archivo, así el comando que lo levanta termina solo).
`up` es idempotente: lo que ya corre con la misma especificación se reutiliza; lo que cambió (otro checkout, otro
artefacto, una dependencia recreada) se reinicia. Los secretos se generan al azar y viven solo en el estado del
orquestador, nunca en el perfil ni en el repo del proyecto.

Marcadores en comandos, entorno y volúmenes: `{secret:n}` (hex), `{secret64:n}` (32 bytes en base64), `{container:servicio}`,
`{artifact:servicio}`, `{file:nombre}` (archivo generado de `[[stack.files]]`) y `{state}`.
"""
from __future__ import annotations

import base64
import glob
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import Callable
from urllib.error import HTTPError
from urllib.request import ProxyHandler, build_opener

from . import paths
from .errors import OrqError
from .profile import ProjectProfile, StackService

WIN = os.name == "nt"
_MARK = re.compile(r"\{(secret|secret64|container|artifact|file):([A-Za-z0-9_.-]+)\}|\{state\}")
Log = Callable[[str], None]


# ---------------------------------------------------------------- estado

def state_dir(profile: ProjectProfile) -> Path:
    p = paths.home() / "stack" / profile.slug
    p.mkdir(parents=True, exist_ok=True)
    return p


def _load(profile: ProjectProfile) -> dict:
    try:
        return json.loads((state_dir(profile) / "estado.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(profile: ProjectProfile, state: dict) -> None:
    (state_dir(profile) / "estado.json").write_text(json.dumps(state, indent=2), encoding="utf-8")


def container_name(profile: ProjectProfile, service: str) -> str:
    return f"orq-{profile.slug}-{service}"


# ---------------------------------------------------------------- utilidades de proceso

def _sh(cmd: str, cwd: Path | None = None, env: dict | None = None, timeout: int = 900,
        stdin: Path | None = None) -> tuple[bool, str]:
    try:
        with (stdin.open("rb") if stdin else open(os.devnull, "rb")) as fin:
            proc = subprocess.run(cmd, shell=True, cwd=cwd, env=env, stdin=fin, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f"timeout ({timeout}s)"
    return proc.returncode == 0, (proc.stdout + proc.stderr).strip()


def _docker(*args: str) -> tuple[bool, str]:
    try:
        proc = subprocess.run(["docker", *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    except FileNotFoundError:
        raise OrqError("no encuentro `docker`: instálalo y abre Docker Desktop para levantar la pila") from None
    return proc.returncode == 0, (proc.stdout + proc.stderr).strip()


def _alive(pid: int | None) -> bool:
    if not pid:
        return False
    if WIN:
        ok, out = _sh(f'tasklist /FI "PID eq {pid}" /NH')
        return ok and str(pid) in out
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _kill(pid: int | None) -> None:
    if not _alive(pid):
        return
    if WIN:
        _sh(f"taskkill /PID {pid} /T /F")
    else:
        try:
            os.killpg(pid, 15)
        except OSError:
            try:
                os.kill(pid, 15)
            except OSError:
                pass


def _listening_pid(port: int) -> int:
    """En Windows el PID de un `spawn` con shell es el del `cmd` intermedio, que termina: al servidor se le sigue por su puerto."""
    if WIN:
        ok, out = _sh("netstat -ano -p tcp")
        for line in out.splitlines():
            if "LISTENING" in line and re.search(rf"[:.]{port}\s", line):
                try:
                    return int(line.split()[-1])
                except ValueError:
                    return 0
        return 0
    ok, out = _sh(f"lsof -ti tcp:{port} -sTCP:LISTEN")
    return int(out.split()[0]) if ok and out.split() else 0


def _tcp_open(port: int) -> bool:
    try:
        with socket.create_connection(("localhost", port), timeout=1):
            return True
    except OSError:
        return False


def _http_ok(url: str) -> bool:
    try:
        opener = build_opener(ProxyHandler({}))
        with opener.open(url, timeout=3) as r:
            return r.status < 500
    except HTTPError as exc:
        return exc.code < 500
    except (OSError, ValueError):
        return False


def _spawn(cmd: str, cwd: Path, env: dict, log_file: Path) -> subprocess.Popen:
    kw: dict = {}
    if WIN:
        # Sin DETACHED_PROCESS: con él los programas de consola pierden su salida redirigida y el log queda vacío.
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    else:
        kw["start_new_session"] = True
    with log_file.open("wb") as out:
        return subprocess.Popen(cmd, shell=True, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out,
                                stderr=subprocess.STDOUT, **kw)


def _tail(file: Path, n: int = 25) -> str:
    try:
        return "\n".join(file.read_text(encoding="utf-8", errors="replace").splitlines()[-n:])
    except OSError:
        return ""


# ---------------------------------------------------------------- resolución

def _service_dir(profile: ProjectProfile, workdir: Path, spec: str) -> Path:
    """`component:<nombre>` = el checkout de la tarea (si no se copió, el del proyecto); `project:<ruta>` o una ruta = el del proyecto."""
    root = profile.root_path
    if spec.startswith("component:"):
        name = spec.split(":", 1)[1]
        comp = next((c for c in profile.components if c.name == name), None)
        if comp is None:
            raise OrqError(f"[stack] cwd `{spec}`: no hay un componente con ese nombre")
        for base in (workdir, root):
            d = base / comp.path
            if d.is_dir():
                return d.resolve()
        raise OrqError(f"[stack] el componente {name} no existe en {workdir} ni en {root}")
    rel = spec.split(":", 1)[1] if spec.startswith("project:") else (spec or ".")
    d = (root / rel).resolve()
    if not d.is_relative_to(root.resolve()) or not d.is_dir():
        raise OrqError(f"[stack] cwd `{spec}`: la carpeta no existe dentro del proyecto")
    return d


def _artifact(service: StackService, cwd: Path, profile: ProjectProfile, log: Log) -> Path | None:
    """Reconstruye (`prepare`) si falta el artefacto o es anterior al último commit del repo del servicio."""
    if not service.artifact:
        return None

    def newest() -> Path | None:
        hits = [Path(h) for h in glob.glob(str(cwd / service.artifact))]
        return max(hits, key=lambda h: h.stat().st_mtime) if hits else None

    found = newest()
    ok, out = _sh("git log -1 --format=%ct", cwd)
    last_commit = float(out) if ok and out.strip().isdigit() else 0.0
    if found is None or found.stat().st_mtime < last_commit:
        if not service.prepare:
            raise OrqError(f"[stack] {service.name}: falta {service.artifact} y no hay `prepare` para construirlo")
        log(f"{service.name}: construyendo ({'falta el artefacto' if found is None else 'es anterior al último commit'})…")
        ok, out = _sh(service.prepare, cwd, timeout=profile.gates.command_timeout_s)
        if not ok:
            raise OrqError(f"[stack] {service.name}: `prepare` falló:\n{out[-1500:]}")
        found = newest()
        if found is None:
            raise OrqError(f"[stack] {service.name}: `prepare` terminó y no dejó {service.artifact} en {cwd}")
    return found


class _Ctx:
    def __init__(self, profile: ProjectProfile, workdir: Path, state: dict, log: Log):
        self.profile, self.workdir, self.state, self.log = profile, workdir, state, log
        self.artifacts: dict[str, Path] = {}
        self.files: dict[str, Path] = {}

    def fill(self, text: str) -> str:
        secrets_map = self.state.setdefault("secretos", {})

        def one(m: re.Match) -> str:
            kind, name = m.group(1), m.group(2)
            if kind is None:
                return state_dir(self.profile).as_posix()
            if kind == "secret":
                return secrets_map.setdefault(f"h:{name}", secrets.token_hex(18))
            if kind == "secret64":
                return secrets_map.setdefault(f"b:{name}", base64.b64encode(secrets.token_bytes(32)).decode())
            if kind == "container":
                return container_name(self.profile, name)
            if kind == "artifact":
                if name not in self.artifacts:
                    raise OrqError(f"[stack] `{{artifact:{name}}}`: ese servicio no tiene `artifact` o no se arrancó antes")
                return str(self.artifacts[name])
            if name not in self.files:
                raise OrqError(f"[stack] `{{file:{name}}}`: no hay un [[stack.files]] con ese nombre")
            return self.files[name].as_posix()
        return _MARK.sub(one, text)


def _render_files(ctx: _Ctx) -> None:
    root = ctx.profile.root_path.resolve()
    for f in ctx.profile.stack.files:
        src = (root / f.src).resolve()
        if not src.is_relative_to(root) or not src.is_file():
            raise OrqError(f"[stack] file `{f.name}`: {f.src} no existe dentro del proyecto")
        text = src.read_text(encoding="utf-8")
        for old, new in f.replace:
            if old not in text:
                raise OrqError(f"[stack] file `{f.name}`: ya no encuentro `{old}` en {f.src}; revisa `replace`")
            text = text.replace(old, new)
        dest = state_dir(ctx.profile) / f.name
        dest.write_text(ctx.fill(text), encoding="utf-8")
        ctx.files[f.name] = dest


def _order(services: list[StackService]) -> list[StackService]:
    by = {s.name: s for s in services}
    out: list[StackService] = []
    seen: set[str] = set()

    def visit(s: StackService, trail: tuple[str, ...]) -> None:
        if s.name in seen:
            return
        if s.name in trail:
            raise OrqError(f"[stack] dependencias en ciclo: {' -> '.join(trail + (s.name,))}")
        for d in s.depends_on:
            if d not in by:
                raise OrqError(f"[stack] {s.name} depende de `{d}`, que no existe")
            visit(by[d], trail + (s.name,))
        seen.add(s.name)
        out.append(s)
    for s in services:
        visit(s, ())
    return out


# ---------------------------------------------------------------- servicios

def _ready(ctx: _Ctx, s: StackService, cwd: Path | None) -> bool:
    r = s.ready
    if r.tcp is not None:
        return _tcp_open(r.tcp)
    if r.http:
        return _http_ok(ctx.fill(r.http))
    if r.cmd:
        return _sh(ctx.fill(r.cmd), cwd)[0]
    return True


def _wait(ctx: _Ctx, s: StackService, cwd: Path | None, proc: subprocess.Popen | None, log_file: Path | None) -> None:
    deadline = time.monotonic() + s.ready.timeout_s
    while time.monotonic() < deadline:
        if _ready(ctx, s, cwd):
            return
        if proc is not None and proc.poll() not in (None, 0):
            raise OrqError(f"[stack] {s.name} terminó con código {proc.poll()} al arrancar.\n{_tail(log_file) if log_file else ''}")
        time.sleep(0.75)
    detail = _tail(log_file) if log_file else _docker("logs", "--tail", "20", container_name(ctx.profile, s.name))[1]
    raise OrqError(f"[stack] {s.name} no respondió en {s.ready.timeout_s} s.\n{detail}")


def _stop_service(profile: ProjectProfile, s: StackService, rec: dict | None) -> None:
    if s.kind == "docker":
        _docker("rm", "-f", container_name(profile, s.name))
        return
    _kill((rec or {}).get("pid"))
    if s.ready.tcp is not None:
        _kill(_listening_pid(s.ready.tcp))


def _start_docker(ctx: _Ctx, s: StackService, spec: str) -> None:
    name = container_name(ctx.profile, s.name)
    _docker("rm", "-f", name)
    for mapping in s.ports:
        host = mapping.split(":")[0]
        if host.isdigit() and _tcp_open(int(host)):
            raise OrqError(f"[stack] {s.name}: el puerto {host} ya está en uso por otra cosa; libéralo o corre `orq stack down`")
    args = ["run", "-d", "--name", name, "--label", f"orq.spec={spec}", "--add-host", "host.docker.internal:host-gateway"]
    for mapping in s.ports:
        args += ["-p", f"127.0.0.1:{mapping}"]
    for k, v in s.env.items():
        args += ["-e", f"{k}={ctx.fill(v)}"]
    for v in s.volumes:
        args += ["-v", ctx.fill(v)]
    ok, out = _docker(*args, s.image, *([ctx.fill(s.command)] if s.command else []))
    if not ok:
        raise OrqError(f"[stack] {s.name}: no pude arrancar el contenedor:\n{out[-1500:]}")


def _service(ctx: _Ctx, s: StackService, gens: dict[str, int]) -> None:
    profile, state = ctx.profile, ctx.state
    recs = state.setdefault("servicios", {})
    rec = recs.get(s.name)
    cwd = _service_dir(profile, ctx.workdir, s.cwd) if (s.kind == "process" or s.cwd) else None
    artifact = _artifact(s, cwd, profile, ctx.log) if (s.artifact and cwd) else None
    if artifact:
        ctx.artifacts[s.name] = artifact
    spec = hashlib.sha256(json.dumps({
        "kind": s.kind, "image": s.image, "command": ctx.fill(s.command) if s.command else "",
        "env": {k: ctx.fill(v) for k, v in sorted(s.env.items())}, "ports": s.ports,
        "volumes": [ctx.fill(v) for v in s.volumes], "cwd": str(cwd) if cwd else "",
        "artifact": f"{artifact}@{artifact.stat().st_mtime}" if artifact else "",
        "deps": {d: gens.get(d, 0) for d in s.depends_on},
    }, sort_keys=True).encode()).hexdigest()[:16]

    if s.kind == "docker":
        ok, out = _docker("inspect", "-f", '{{.State.Running}} {{index .Config.Labels "orq.spec"}}',
                          container_name(profile, s.name))
        same = ok and out.split()[:2] == ["true", spec]
    else:
        same = bool(rec and rec.get("spec") == spec)
    explicit = s.ready.tcp is not None or bool(s.ready.http) or bool(s.ready.cmd)
    if same and _ready(ctx, s, cwd) and (s.kind == "docker" or explicit or _alive((rec or {}).get("pid"))):
        recs[s.name] = rec or {"spec": spec, "pid": None, "gen": 1, "after_up": False}
        gens[s.name] = recs[s.name]["gen"]
        return

    _stop_service(profile, s, rec)
    ctx.log(f"{s.name}: arrancando…")
    proc, log_file = None, None
    if s.kind == "docker":
        _start_docker(ctx, s, spec)
        pid = None
    else:
        log_file = state_dir(profile) / f"{s.name}.log"
        env = {**os.environ, **{k: ctx.fill(v) for k, v in s.env.items()}}
        proc = _spawn(ctx.fill(s.command), cwd, env, log_file)
        pid = proc.pid
    gen = (rec or {}).get("gen", 0) + 1
    recs[s.name] = {"spec": spec, "pid": pid, "gen": gen, "after_up": False}
    _save(profile, state)
    _wait(ctx, s, cwd, proc, log_file)
    gens[s.name] = gen
    if s.after_up and not recs[s.name]["after_up"]:
        ctx.log(f"{s.name}: preparando datos…")
        ok, out = _sh(ctx.fill(s.after_up), cwd, timeout=profile.gates.command_timeout_s)
        if not ok:
            raise OrqError(f"[stack] {s.name}: `after_up` falló:\n{out[-1500:]}")
        recs[s.name]["after_up"] = True
    _save(profile, state)


# ---------------------------------------------------------------- API

def up(profile: ProjectProfile, workdir: Path, log: Log = lambda m: None) -> list[str]:
    """Levanta los servicios que falten, en orden de dependencias. Devuelve los nombres que quedaron arriba."""
    if not profile.stack.services:
        return []
    if any(s.kind == "docker" for s in profile.stack.services):
        ok, out = _docker("info")
        if not ok:
            raise OrqError("Docker no responde: abre Docker Desktop y vuelve a intentar")
    state = _load(profile)
    ctx = _Ctx(profile, workdir, state, log)
    _render_files(ctx)
    gens: dict[str, int] = {}
    for s in _order(profile.stack.services):
        _service(ctx, s, gens)
    _save(profile, state)
    return [s.name for s in profile.stack.services]


def down(profile: ProjectProfile, log: Log = lambda m: None) -> None:
    state = _load(profile)
    recs = state.get("servicios", {})
    try:
        ordered = _order(profile.stack.services)
    except OrqError:  # bajar nunca debe fallar por una configuración rota: se usa el orden declarado
        ordered = list(profile.stack.services)
    for s in reversed(ordered):
        _stop_service(profile, s, recs.get(s.name))
    state["servicios"] = {}
    _save(profile, state)
    log("pila detenida")


def status(profile: ProjectProfile) -> list[dict]:
    state = _load(profile)
    recs = state.get("servicios", {})
    out = []
    for s in profile.stack.services:
        if s.kind == "docker":
            ok, res = _docker("inspect", "-f", "{{.State.Running}}", container_name(profile, s.name))
            up_ = ok and res.strip() == "true"
        elif s.ready.tcp is not None:
            up_ = _tcp_open(s.ready.tcp)
        else:
            up_ = _alive((recs.get(s.name) or {}).get("pid"))
        out.append({"service": s.name, "kind": s.kind, "up": up_})
    return out


def reset(profile: ProjectProfile) -> None:
    """Borra el estado y los archivos generados (secretos incluidos). La pila debe estar abajo."""
    shutil.rmtree(state_dir(profile), ignore_errors=True)
