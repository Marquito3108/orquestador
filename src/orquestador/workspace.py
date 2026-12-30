"""Copia de trabajo de una tarea, cambios, diff y comandos del proyecto. Git solo lo ejecuta este módulo, nunca un agente.

Sin tope de archivos por tarea: el diff se calcula por lotes de rutas (la línea de comandos de Windows tiene ~32k
caracteres) y la revisión se reparte en partes que caben en el contexto del revisor.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import subprocess
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import adr as adr_mod
from . import paths
from .detect import SKIP_DIRS
from .errors import OrqError
from .owners import is_e2e
from .permissions import matches
from .profile import Component, ProjectProfile
from .shell import run_shell

REVIEW_BATCH_CHARS = 150_000   # contexto de diff por llamada al revisor
FILE_DIFF_CHARS = 120_000      # un solo archivo mayor que esto se revisa recortado y se reporta
PATHS_PER_CALL = 60            # rutas por invocación de git
LINKED_DEP_DIRS = ("node_modules",)
_REPARSE = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT: junction o symlink de directorio en Windows


def git(cwd: Path, *args: str, check: bool = True) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and proc.returncode != 0:
        raise OrqError(f"git {' '.join(args[:3])}… en {cwd} falló: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout


def _chunks(items: list[str], n: int = PATHS_PER_CALL):
    for i in range(0, len(items), n):
        yield items[i:i + n]


@dataclass
class Repo:
    rel: str      # ruta del checkout dentro de la copia de trabajo ("." = la raíz)
    source: str   # repo original
    branch: str
    base: str = ""  # rama a la que se fusiona al cerrar; vacío en tareas anteriores a ese paso


@dataclass
class Workdir:
    path: Path
    repos: list[Repo] = field(default_factory=list)  # vacío = se trabaja en la carpeta del proyecto, sin git propio

    @property
    def isolated(self) -> bool:
        return bool(self.repos)

    def to_state(self) -> dict:
        return {"workdir": str(self.path), "repos": [asdict(r) for r in self.repos]}

    @classmethod
    def from_state(cls, state: dict) -> "Workdir":
        return cls(Path(state["workdir"]), [Repo(**r) for r in state.get("repos", [])])

    @property
    def branches(self) -> list[str]:
        return sorted({r.branch for r in self.repos})


def branch_name(task_id: str) -> str:
    return f"orq/{task_id}"


def planning_dir(profile: ProjectProfile) -> Workdir:
    root = profile.root_path
    if not root.is_dir():
        raise OrqError(f"la raíz del proyecto no existe: {root}")
    return Workdir(root)


def _has_commit(repo: Path) -> bool:
    return git(repo, "rev-parse", "--verify", "-q", "HEAD", check=False).strip() != ""


def current_branch(repo: Path) -> str:
    name = git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    if not name or name == "HEAD":
        raise OrqError(f"{repo} no está en una rama")
    return name


def _add_worktree(source: Path, dest: Path, branch: str, base: str | None) -> None:
    if dest.exists():
        return
    if not (source / ".git").exists():
        raise OrqError(f"{source} no es un repo git")
    if not _has_commit(source):
        raise OrqError(f"el repo {source} no tiene commits: haz un commit inicial")
    dest.parent.mkdir(parents=True, exist_ok=True)
    exists = git(source, "rev-parse", "--verify", "-q", f"refs/heads/{branch}", check=False).strip()
    if exists:
        git(source, "worktree", "add", str(dest), branch)
    else:
        git(source, "worktree", "add", "-b", branch, str(dest), base or "HEAD")


def components_for(profile: ProjectProfile, files: list[str]) -> tuple[list[Component], list[str]]:
    """Componentes-repo que toca el plan y archivos que no caen en ninguno."""
    repos = sorted((c for c in profile.components if c.repo), key=lambda c: -len(c.path))
    hit: dict[str, Component] = {}
    orphans = []
    for f in files:
        f = f.replace("\\", "/").removeprefix("./")
        comp = next((c for c in repos if f == c.path or f.startswith(c.path + "/")), None)
        if comp:
            hit[comp.name] = comp
        else:
            orphans.append(f)
    return list(hit.values()), orphans


def isolate(profile: ProjectProfile, task_id: str, plan_files: list[str], *,
            base_commits: dict[str, str] | None = None) -> Workdir:
    """Copia de trabajo de la tarea, creada DESPUÉS de aprobar el plan (el planificador lee el proyecto original)."""
    root = profile.root_path
    iso = profile.workspace.isolation
    if iso == "in_place":
        return Workdir(root)
    dest = paths.worktrees_dir(profile.slug) / task_id
    branch = branch_name(task_id)
    pinned = base_commits or {}
    if iso == "worktree":
        base = profile.workspace.base_branch or current_branch(root)
        _add_worktree(root, dest, branch, pinned.get(".", base))
        if "." in pinned and git(dest, "rev-parse", "HEAD").strip() != pinned["."]:
            raise OrqError(f"{dest} no está en la base de diseño verificada ({pinned['.']})")
        _link_dependencies(profile, dest, profile.components)
        return Workdir(dest, [Repo(".", str(root), branch, base)])
    comps, orphans = components_for(profile, plan_files)
    if orphans:
        raise OrqError("el plan toca archivos fuera de los repos de componentes: " + ", ".join(orphans[:20]))
    if not comps:
        raise OrqError("el plan no toca ningún componente con repo propio")
    dest.mkdir(parents=True, exist_ok=True)
    repos = []
    for c in comps:
        source = root / c.path
        base = profile.workspace.base_branch or current_branch(source)
        _add_worktree(source, dest / c.path, branch, pinned.get(c.path, base))
        if c.path in pinned and git(dest / c.path, "rev-parse", "HEAD").strip() != pinned[c.path]:
            raise OrqError(f"{dest / c.path} no está en la base de diseño verificada ({pinned[c.path]})")
        repos.append(Repo(c.path, str(source), branch, base))
    _link_dependencies(profile, dest, comps)
    return Workdir(dest, repos)


def _link_dependencies(profile: ProjectProfile, dest: Path, comps: list[Component]) -> None:
    """Las dependencias instaladas no están en git: el worktree enlaza las del checkout principal."""
    for comp in comps:
        for name in LINKED_DEP_DIRS:
            src = profile.root_path / comp.path / name
            link = dest / comp.path / name
            if not src.is_dir() or link.exists():
                continue
            link.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.symlink(src, link, target_is_directory=True)
            except OSError:
                if os.name == "nt":
                    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(src)], capture_output=True)


# ---------------------------------------------------------------- cambios

def snapshot(root: Path) -> dict[str, str]:
    out = {}
    for cur, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            p = Path(cur) / f
            try:
                st = p.stat()
                digest = (hashlib.sha1(p.read_bytes()).hexdigest() if st.st_size < 2_000_000
                          else f"{st.st_size}:{st.st_mtime_ns}")
            except OSError:
                continue
            out[p.relative_to(root).as_posix()] = digest
    return out


def _prefix(rel: str, name: str) -> str:
    return name if rel == "." else f"{rel}/{name}"


def _linked(name: str) -> bool:
    return any(name == d or name.startswith(f"{d}/") or f"/{d}/" in name for d in LINKED_DEP_DIRS)


def changed_files(wd: Workdir, before: dict[str, str] | None, ignore: list[str] = ()) -> list[str]:
    ignore = list(ignore)
    if wd.isolated:
        out = []
        for r in wd.repos:
            for line in git(wd.path / r.rel, "status", "--porcelain", "-uall").splitlines():
                name = line[3:].split(" -> ")[-1].strip().strip('"')
                full = _prefix(r.rel, name) if name else ""
                if name and not _linked(name) and not matches(full, ignore):
                    out.append(full)
        return sorted(out)
    after = snapshot(wd.path)
    before = before or {}
    changed = {k for k in after if before.get(k) != after[k]} | (before.keys() - after.keys())
    return sorted(f for f in changed if not matches(f, ignore))


def _repo_of(wd: Workdir, f: str) -> tuple[Repo, str]:
    for r in sorted(wd.repos, key=lambda r: -len(r.rel)):
        if r.rel == ".":
            return r, f
        if f.startswith(r.rel + "/"):
            return r, f[len(r.rel) + 1:]
    raise OrqError(f"{f} no pertenece a ningún repo de la tarea")


def file_diffs(wd: Workdir, files: list[str]) -> dict[str, str]:
    """Diff por archivo, sin límite de cantidad (git se invoca por lotes de rutas)."""
    if not wd.isolated:
        out = {}
        for f in files:
            p = wd.path / f
            out[f] = f"=== {f} ===\n" + (p.read_text(encoding="utf-8", errors="replace") if p.is_file() else "(eliminado)")
        return out
    by_repo: dict[str, list[str]] = {}
    repos = {r.rel: r for r in wd.repos}
    for f in files:
        r, inner = _repo_of(wd, f)
        by_repo.setdefault(r.rel, []).append(inner)
    out: dict[str, str] = {}
    for rel, inner_files in by_repo.items():
        cwd = wd.path / rel
        present = [f for f in inner_files if (cwd / f).exists()]
        for batch in _chunks(present):
            git(cwd, "add", "-N", "--", *batch)
        for batch in _chunks(inner_files):
            text = git(cwd, "diff", "HEAD", "--", *batch)
            for block in ("\n" + text).split("\ndiff --git ")[1:]:
                header = block.split("\n", 1)[0]
                name = header.split(" b/", 1)[-1].strip().strip('"')
                out[_prefix(repos[rel].rel, name)] = "diff --git " + block
    return out


def review_batches(diffs: dict[str, str], budget: int = REVIEW_BATCH_CHARS) -> tuple[list[dict], list[str]]:
    """Reparte los diffs en partes que caben en el contexto del revisor. Devuelve (partes, archivos recortados)."""
    batches: list[dict] = []
    cur_files: list[str] = []
    cur_text: list[str] = []
    size = 0
    clipped = []
    for f in sorted(diffs):
        d = diffs[f]
        if len(d) > FILE_DIFF_CHARS:
            clipped.append(f)
            half = FILE_DIFF_CHARS // 2
            d = d[:half] + f"\n… [{len(d) - FILE_DIFF_CHARS} caracteres omitidos de {f}] …\n" + d[-half:]
        if cur_files and size + len(d) > budget:
            batches.append({"files": cur_files, "text": "\n".join(cur_text)})
            cur_files, cur_text, size = [], [], 0
        cur_files.append(f)
        cur_text.append(d)
        size += len(d)
    if cur_files:
        batches.append({"files": cur_files, "text": "\n".join(cur_text)})
    return batches, clipped


def remove_planned(wd: Workdir, rels: list[str]) -> list[str]:
    """Quita archivos que el plan marcó en `remove`. Git lo confirma después el orquestador, no un agente."""
    root = wd.path.resolve()
    removed = []
    for raw in rels:
        rel = raw.replace("\\", "/").strip().lstrip("./")
        if not rel or rel.startswith("/") or ":" in rel or ".." in rel.split("/"):
            continue
        target = (root / rel).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            continue
        if target.is_file():
            target.unlink()
            removed.append(rel)
    return removed


def commit(wd: Workdir, message: str, files: list[str]) -> list[dict]:
    """Commitea exactamente los archivos revisados (no lo que hayan dejado pruebas o builds)."""
    by_repo: dict[str, list[str]] = {}
    for f in files:
        r, inner = _repo_of(wd, f)
        by_repo.setdefault(r.rel, []).append(inner)
    out = []
    for r in wd.repos:
        cwd = wd.path / r.rel
        for batch in _chunks(by_repo.get(r.rel, [])):
            git(cwd, "add", "-A", "--", *batch)
        if not git(cwd, "diff", "--cached", "--name-only").strip():
            continue
        git(cwd, "-c", "user.name=orq", "-c", "user.email=orq@localhost", "commit", "-q", "-m", message)
        out.append({"repo": r.rel, "branch": r.branch, "sha": git(cwd, "rev-parse", "HEAD").strip()})
    return out


def pending_adrs(wd: Workdir, changed: list[str], adr_dir: str = "docs/adr") -> list[str]:
    """ADR del proyecto que esta tarea tocó y que todavía no están aceptados (en cualquier repo del worktree)."""
    found = []
    for rel in changed:
        norm = rel.replace("\\", "/")
        if f"/{adr_dir}/" not in f"/{norm}" or not norm.endswith(".md") or not adr_mod.NAME.match(norm.rsplit("/", 1)[-1]):
            continue
        path = wd.path / norm
        if not path.is_file():
            continue
        _, status, _ = adr_mod.parse(path.read_text(encoding="utf-8", errors="replace"))
        if status != "aceptado":
            found.append(norm)
    return found


def accept_adrs(wd: Workdir, rels: list[str], changed: list[str], adr_dir: str = "docs/adr") -> list[str]:
    """Pasa a aceptado solo los ADR que el cierre nombró y que esta tarea cambió."""
    allowed = set(pending_adrs(wd, changed, adr_dir))
    done = []
    for rel in rels:
        norm = rel.replace("\\", "/")
        if norm not in allowed:
            raise OrqError(f"el cierre no puede aceptar {norm}: no es un ADR pendiente de esta tarea")
        path = wd.path / norm
        path.write_text(adr_mod.set_status_text(path.read_text(encoding="utf-8"), "aceptado"), encoding="utf-8")
        done.append(norm)
    return done


def _base_of(profile: ProjectProfile, repo: Repo) -> str:
    if repo.base:
        return repo.base
    if profile.workspace.base_branch:
        return profile.workspace.base_branch
    source = Path(repo.source)
    current = current_branch(source)
    if current.startswith("orq/"):
        raise OrqError(f"{source} está en {current}: no hay rama base donde fusionar")
    return current


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _merge_lock(slug: str, repo_rel: str):
    folder = paths.home() / "locks"
    folder.mkdir(parents=True, exist_ok=True)
    safe = repo_rel.replace("\\", "/").replace("/", "_") or "raiz"
    lock = folder / f"{slug}-{safe}.lock"
    deadline = time.time() + 180
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            return fd, lock
        except FileExistsError:
            try:
                holder = int(lock.read_text(encoding="utf-8").strip() or "0")
            except (OSError, ValueError):
                holder = 0
            if holder and not _pid_alive(holder):
                lock.unlink(missing_ok=True)
                continue
            if time.time() > deadline:
                raise OrqError(f"otro cierre sigue fusionando {repo_rel}")
            time.sleep(0.2)


def merge_close(profile: ProjectProfile, wd: Workdir, task_id: str, title: str) -> list[str]:
    """Fusiona cada rama orq/<tarea> a su base con --no-ff. Un repo a la vez."""
    if not wd.isolated:
        raise OrqError("no hay rama de tarea que fusionar")
    merged = []
    for repo in wd.repos:
        source = Path(repo.source)
        base = _base_of(profile, repo)
        fd, lock = _merge_lock(profile.slug, repo.rel)
        try:
            if git(source, "status", "--porcelain").strip():
                raise OrqError(f"{source} tiene cambios sin commit: no se fusiona {repo.branch}")
            current = current_branch(source)
            if current != base:
                raise OrqError(f"{source} está en {current}, no en la base {base}")
            already = subprocess.run(["git", "merge-base", "--is-ancestor", repo.branch, base], cwd=source,
                                     capture_output=True)
            if already.returncode == 0:
                merged.append(f"{repo.rel}:{base}")
                continue
            proc = subprocess.run(
                ["git", "-c", "user.name=orq", "-c", "user.email=orq@localhost",
                 "merge", "--no-ff", "-m", f"{task_id}: {title}", repo.branch],
                cwd=source, capture_output=True, text=True, encoding="utf-8", errors="replace")
            if proc.returncode != 0:
                git(source, "merge", "--abort", check=False)
                raise OrqError(f"el merge de {repo.branch} a {base} falló: {proc.stderr.strip() or proc.stdout.strip()}")
            merged.append(f"{repo.rel}:{base}")
        finally:
            os.close(fd)
            lock.unlink(missing_ok=True)
    return merged


def task_worktree(slug: str, task_id: str) -> Path:
    if not task_id or task_id in (".", "..") or "/" in task_id or "\\" in task_id:
        raise OrqError(f"id de tarea inválido para el worktree: {task_id}")
    return paths.worktrees_dir(slug) / task_id


def _is_link(path: Path) -> bool:
    """Symlink o junction. Hay que mirarlo con lstat: seguir el enlace borraría el destino."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & _REPARSE)


def _drop_link(path: Path) -> None:
    """Quita el enlace y deja intacto el directorio al que apunta."""
    if os.name == "nt":
        os.rmdir(path)
        return
    try:
        path.unlink()
    except OSError:
        os.rmdir(path)


def unlink_links(root: Path) -> None:
    """Suelta junctions y symlinks antes de borrar. No entra en ellos."""
    if not root.exists() and not _is_link(root):
        return
    if _is_link(root):
        _drop_link(root)
        return
    for cur, dirs, files in os.walk(root, topdown=True, followlinks=False):
        kept = []
        for name in dirs:
            path = Path(cur) / name
            if _is_link(path):
                _drop_link(path)
            else:
                kept.append(name)
        dirs[:] = kept
        for name in files:
            path = Path(cur) / name
            if _is_link(path):
                _drop_link(path)


def _discover(profile: ProjectProfile, dest: Path) -> Workdir:
    if (dest / ".git").exists():
        return Workdir(dest, [Repo(".", str(profile.root_path), "")])
    repos = []
    for comp in profile.components:
        if comp.repo and (dest / comp.path / ".git").exists():
            repos.append(Repo(comp.path, str(profile.root_path / comp.path), ""))
    return Workdir(dest, repos)


def dirty_worktrees(profile: ProjectProfile, task_id: str, wd: Workdir | None = None) -> list[str]:
    dest = task_worktree(profile.slug, task_id)
    if not dest.exists():
        return []
    wd = wd if wd and wd.isolated else _discover(profile, dest)
    dirty = [r.rel for r in wd.repos if (dest / r.rel).is_dir()
             and git(dest / r.rel, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none").strip()]
    repo_paths = {dest / r.rel for r in wd.repos}
    # En multi_repo también puede haber un archivo de trabajo al lado de los repos.
    if dest not in repo_paths:
        parents = {parent for child in repo_paths for parent in child.parents if parent.is_relative_to(dest)}
        for parent in parents:
            if parent.is_dir():
                dirty.extend(str(child.relative_to(dest)) for child in parent.iterdir()
                             if child not in repo_paths and child not in parents)
    return dirty


def retire(profile: ProjectProfile, task_id: str, wd: Workdir | None = None, *, discard: bool = True) -> bool:
    """Quita el checkout de una tarea que ya no se va a reanudar. La rama `orq/<tarea>` se conserva.

    Primero suelta los enlaces a `node_modules` del checkout principal. `git worktree remove` no debe
    seguir una junction: en Windows eso borraría las dependencias del proyecto.
    """
    dest = task_worktree(profile.slug, task_id)
    if not dest.exists():
        return False
    home = paths.worktrees_dir(profile.slug).resolve()
    if dest.resolve().parent != home or dest.resolve().name != task_id:
        raise OrqError(f"el worktree {dest} no está en la carpeta de la tarea")
    if wd is None or not wd.isolated:
        wd = _discover(profile, dest)
    if not wd.repos:
        raise OrqError(f"no encontré el repo del worktree {dest}")
    if not discard and dirty_worktrees(profile, task_id, wd):
        return False
    unlink_links(dest)
    for repo in wd.repos:
        target = dest if repo.rel == "." else dest / repo.rel
        source = Path(repo.source)
        if not source.is_dir():
            raise OrqError(f"el repo original no está: {source}")
        if target.exists():
            flags = ["--force"] if discard else []
            proc = subprocess.run(["git", "worktree", "remove", *flags, str(target)], cwd=source,
                                  capture_output=True, text=True, encoding="utf-8", errors="replace")
            if proc.returncode != 0 and target.exists():
                raise OrqError(f"no se pudo retirar {target}: {proc.stderr.strip() or proc.stdout.strip()}")
        git(source, "worktree", "prune", check=False)
    if dest.exists():
        unlink_links(dest)
        if dest.resolve().parent != home:
            raise OrqError(f"el worktree {dest} salió de su carpeta al retirarlo")
        shutil.rmtree(dest)
    return True


def push(wd: Workdir, remote: str, commits: list[dict]) -> list[str]:
    pushed = []
    for c in commits:
        if not c["branch"].startswith("orq/"):
            raise OrqError("solo se publican ramas orq/*")
        cwd = wd.path / c["repo"]
        remotes = git(cwd, "remote").split()
        if remote not in remotes:
            raise OrqError(f"el repo {c['repo']} no tiene el remote {remote!r} (tiene: {', '.join(remotes) or 'ninguno'})")
        git(cwd, "push", "-u", remote, c["branch"])
        pushed.append(f"{c['repo']}:{c['branch']}")
    return pushed


# ---------------------------------------------------------------- comandos del proyecto (los corre el orquestador)

def _run(cmd: str, cwd: Path, timeout_s: int, kind: str, env: dict[str, str] | None = None) -> tuple[bool, int, str]:
    code, out, err = run_shell(cmd, cwd, {**os.environ, **env} if env else None, timeout_s)
    if code is not None:
        return code == 0, code, out + err
    hint = ""
    if kind == "test":
        hint = (" Si las pruebas ya pasaron, la suite no terminó sola: algo queda abierto (conexión a BD, servidor, "
                "timer). Ciérralo al final de las pruebas en vez de subir el tope.")
    elif kind == "e2e":
        hint = (" La e2e no terminó en el tope: no es un fallo del código de la tarea. Acota el comando `e2e` del perfil "
                "a las specs de la tarea con `{specs}` o sube `gates.command_timeout_s`.")
    return False, -1, f"{(out + err)[-2000:]}\ntimeout ({timeout_s}s).{hint}"


def run_setup(profile: ProjectProfile, workdir: Path) -> list[dict]:
    """Levanta lo que las pruebas necesitan (BD, colas) antes de los checks. Un fallo aquí no es del código de la tarea:
    se lanza OrqError, la tarea queda `failed` y `orq run` reintenta el paso (ADR 0015)."""
    done = []
    for comp in profile.components:
        cwd = workdir / comp.path
        cmd = comp.commands.setup
        if not cmd or not cwd.is_dir():
            continue
        ok, code, out = _run(cmd, cwd, profile.gates.command_timeout_s, "setup")
        if not ok:
            raise OrqError(f"setup de {comp.name} (`{cmd}`) falló con código {code}: el entorno de pruebas no está listo.\n"
                           f"{out[-1500:]}")
        done.append({"component": comp.name, "kind": "setup", "cmd": cmd, "ok": True, "code": code, "tail": out[-500:]})
    return done


def run_capture(profile: ProjectProfile, workdir: Path, comp: Component, env: dict[str, str]) -> tuple[bool, str]:
    """Ejecuta el adaptador de captura con el contrato preparado por capture_flow."""
    ok, code, out = _run(comp.commands.capture or "", workdir / comp.path, profile.gates.command_timeout_s, "capture", env)
    return ok, "" if ok else f"`{comp.commands.capture}` ({comp.name}) terminó con código {code}:\n{out[-1500:]}"


SPECS_MARK = "{specs}"
_SAFE_SPEC = re.compile(r"[\w./@+\- \[\]()]+")


def e2e_specs(comp: Component, workdir: Path, changed: list[str] | None) -> list[str]:
    """Specs e2e que la tarea creó o cambió en este componente, relativas a su carpeta (ADR 0045). Solo archivos de
    prueba que existen: un helper de `e2e/` no es una spec y una spec borrada no se puede correr."""
    prefix = "" if comp.path == "." else comp.path + "/"
    out = []
    for raw in changed or []:
        f = raw.replace("\\", "/").removeprefix("./")
        if not f.startswith(prefix):
            continue
        rel = f[len(prefix):]
        name = rel.rsplit("/", 1)[-1]
        if not is_e2e(rel) or not any(tag in name for tag in (".spec.", ".test.", ".e2e.", ".cy.")):
            continue
        if not (workdir / comp.path / rel).is_file():
            continue
        if rel.startswith("-") or not _SAFE_SPEC.fullmatch(rel):
            raise OrqError(f"e2e de {comp.name}: el nombre de spec `{rel}` no se puede pasar al comando; renómbrala")
        out.append(rel)
    return sorted(set(out))


def run_checks(profile: ProjectProfile, workdir: Path, kinds: tuple[str, ...],
               changed: list[str] | None = None) -> list[dict]:
    """Corre los comandos del perfil. Los tipos de `quality.advisory_checks` (audit, por omisión) se reportan pero no
    hacen fallar la tarea: suelen señalar deuda previa que el agente no puede resolver en su zona.

    Si el comando `e2e` lleva `{specs}`, corre solo las specs e2e que la tarea cambió (`changed`); sin ninguna, no se
    ejecuta (ADR 0045)."""
    results = []
    advisory = set(profile.quality.advisory_checks)
    for comp in profile.components:
        cwd = workdir / comp.path
        if not cwd.is_dir():  # multi_repo: solo existen los componentes que toca la tarea
            continue
        for kind, cmd in comp.commands.items():
            if kind not in kinds:
                continue
            specs = None
            if kind == "e2e" and SPECS_MARK in cmd:
                specs = e2e_specs(comp, workdir, changed)
                if not specs:
                    continue
                cmd = cmd.replace(SPECS_MARK, " ".join(f'"{s}"' for s in specs))
            ok, code, out = _run(cmd, cwd, profile.gates.command_timeout_s, kind)
            result = {"component": comp.name, "kind": kind, "cmd": cmd, "ok": ok, "code": code,
                      "tail": out[-3000:], "advisory": kind in advisory}
            if specs:
                result["specs"] = specs
            if kind == "e2e":
                # El resumen de un runner puede quedar fuera de la cola (por ejemplo, después hay logs de teardown).
                clean = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", out)
                result["skipped"] = bool(re.search(
                    r"\b(?:[1-9]\d*\s+(?:skipped|pending|todo)|no tests (?:were )?found)\b", clean, re.I))
                result["executed"] = bool(re.search(r"\b[1-9]\d*\s+(?:passed|passing)\b", clean, re.I))
            if not ok and kind in ("test", "e2e"):
                result["diagnostic_log"] = out[-32000:]
            results.append(result)
    return results
