"""Copia de trabajo de una tarea, cambios, diff y comandos del proyecto. Git solo lo ejecuta este módulo, nunca un agente.

Sin tope de archivos por tarea: el diff se calcula por lotes de rutas (la línea de comandos de Windows tiene ~32k
caracteres) y la revisión se reparte en partes que caben en el contexto del revisor.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import paths
from .detect import SKIP_DIRS
from .errors import OrqError
from .permissions import matches
from .profile import Component, ProjectProfile

REVIEW_BATCH_CHARS = 150_000   # contexto de diff por llamada al revisor
FILE_DIFF_CHARS = 120_000      # un solo archivo mayor que esto se revisa recortado y se reporta
PATHS_PER_CALL = 60            # rutas por invocación de git
LINKED_DEP_DIRS = ("node_modules",)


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


def isolate(profile: ProjectProfile, task_id: str, plan_files: list[str]) -> Workdir:
    """Copia de trabajo de la tarea, creada DESPUÉS de aprobar el plan (el planificador lee el proyecto original)."""
    root = profile.root_path
    iso = profile.workspace.isolation
    if iso == "in_place":
        return Workdir(root)
    dest = paths.worktrees_dir(profile.slug) / task_id
    branch = branch_name(task_id)
    if iso == "worktree":
        _add_worktree(root, dest, branch, profile.workspace.base_branch)
        _link_dependencies(profile, dest, profile.components)
        return Workdir(dest, [Repo(".", str(root), branch)])
    comps, orphans = components_for(profile, plan_files)
    if orphans:
        raise OrqError("el plan toca archivos fuera de los repos de componentes: " + ", ".join(orphans[:20]))
    if not comps:
        raise OrqError("el plan no toca ningún componente con repo propio")
    dest.mkdir(parents=True, exist_ok=True)
    repos = []
    for c in comps:
        _add_worktree(root / c.path, dest / c.path, branch, profile.workspace.base_branch)
        repos.append(Repo(c.path, str(root / c.path), branch))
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

def _run(cmd: str, cwd: Path, timeout_s: int, kind: str) -> tuple[bool, int, str]:
    try:
        proc = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout_s)
        return proc.returncode == 0, proc.returncode, proc.stdout + proc.stderr
    except subprocess.TimeoutExpired as e:
        partial = ""
        for chunk in (e.stdout, e.stderr):
            if chunk:
                partial += chunk.decode("utf-8", "replace") if isinstance(chunk, bytes) else chunk
        hint = (" Si las pruebas ya pasaron, la suite no terminó sola: algo queda abierto (conexión a BD, servidor, "
                "timer). Ciérralo al final de las pruebas en vez de subir el tope." if kind in ("test", "e2e") else "")
        return False, -1, f"{partial[-2000:]}\ntimeout ({timeout_s}s).{hint}"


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


def run_checks(profile: ProjectProfile, workdir: Path, kinds: tuple[str, ...]) -> list[dict]:
    """Corre los comandos del perfil. Los tipos de `quality.advisory_checks` (audit, por omisión) se reportan pero no
    hacen fallar la tarea: suelen señalar deuda previa que el agente no puede resolver en su zona."""
    results = []
    advisory = set(profile.quality.advisory_checks)
    for comp in profile.components:
        cwd = workdir / comp.path
        if not cwd.is_dir():  # multi_repo: solo existen los componentes que toca la tarea
            continue
        for kind, cmd in comp.commands.items():
            if kind not in kinds:
                continue
            ok, code, out = _run(cmd, cwd, profile.gates.command_timeout_s, kind)
            results.append({"component": comp.name, "kind": kind, "cmd": cmd, "ok": ok, "code": code,
                            "tail": out[-3000:], "advisory": kind in advisory})
    return results
