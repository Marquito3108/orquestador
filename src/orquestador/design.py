"""Diseño de referencia del proyecto (ADR 0040): se exporta de una versión fija y se liga con ids de pantalla.

Aquí todo es determinista: qué versión es, qué archivos trae, qué imagen corresponde a cada pantalla y qué pantallas se
quedan sin comparar. Lo que juzga un agente (si la pantalla construida se parece) está en el nodo `visual` del grafo.
"""
from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import paths
from .detect import SECRET_DEFAULTS
from .errors import OrqError
from .owners import UI_KINDS, is_infra, is_test
from .permissions import matches
from .profile import Component, ProjectProfile

IMAGES = (".png", ".jpg", ".jpeg", ".webp")
IMAGE_TOKEN = re.compile(r"[^\s|`()\[\]\"'<>,;]+\.(?:png|jpe?g|webp)", re.I)
SCREENS_PER_CALL = 4  # pantallas por llamada al rol visual: cada una trae varias imágenes
COMMIT = re.compile(r"[0-9a-f]{7,40}")


@dataclass
class Screen:
    id: str
    label: str = ""
    images: list[str] = field(default_factory=list)  # relativas a la carpeta exportada


@dataclass
class Reference:
    root: Path
    ref: str
    commit: str
    screens: dict[str, Screen] = field(default_factory=dict)
    docs: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)  # lo que el índice cita y no existe

    def images(self, screen: str) -> list[str]:
        found = self.screens.get(screen.upper())
        return found.images if found else []


# ---------------------------------------------------------------- versión fija

def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True)


def resolve_commit(source: Path, ref: str) -> str:
    """Commit de una etiqueta o de un hash. Una rama se rechaza: cambia sola y dos tareas verían diseños distintos."""
    if _git(source, "rev-parse", "--git-dir").returncode != 0:
        raise OrqError(f"{source} no es un repo git: el diseño se lee de una versión fija")
    is_tag = _git(source, "show-ref", "--verify", "--quiet", f"refs/tags/{ref}").returncode == 0
    if not is_tag and not COMMIT.fullmatch(ref):
        raise OrqError(f"design.ref debe ser una etiqueta o un commit de {source.name}, y {ref!r} no lo es. Si la etiqueta "
                       "es nueva, tráela con `git fetch --tags` en esa carpeta")
    proc = _git(source, "rev-parse", "--verify", "--quiet", (f"refs/tags/{ref}" if is_tag else ref) + "^{commit}")
    commit = proc.stdout.decode().strip()
    if proc.returncode != 0 or not (is_tag or commit.startswith(ref)):  # una rama puede llamarse como un hash
        raise OrqError(f"design.ref: el commit {ref} no está en {source.name}; tráelo con `git fetch` en esa carpeta")
    return commit


def _export(profile: ProjectProfile, source: Path, commit: str) -> Path:
    """Copia `design.paths` de ese commit a ORQ_HOME. Si ya se exportó, se reutiliza."""
    wanted = profile.design.paths
    key = hashlib.sha256("\n".join([*wanted, "--", *profile.permissions.secret_paths]).encode()).hexdigest()[:8]
    dest = paths.design_dir(profile.slug) / f"{commit[:12]}-{key}"
    if dest.is_dir():
        return dest
    proc = _git(source, "archive", "--format=tar", commit, "--", *wanted)
    if proc.returncode != 0:
        raise OrqError("design.paths no se pudo leer de esa versión: "
                       + proc.stderr.decode("utf-8", "replace").strip()[:500])
    tmp = Path(tempfile.mkdtemp(prefix="tmp-", dir=dest.parent))
    secret = [*SECRET_DEFAULTS, *profile.permissions.secret_paths]
    try:
        with tarfile.open(fileobj=io.BytesIO(proc.stdout)) as tar:
            for member in tar.getmembers():
                if member.isfile() and not matches(member.name, secret):
                    tar.extract(member, tmp, filter="data")
                    os.chmod(tmp / member.name, stat.S_IREAD)
        try:
            tmp.rename(dest)
        except OSError:
            if not dest.is_dir():  # otra tarea la exportó primero: sirve la suya
                raise
    finally:
        if tmp.is_dir():
            _remove(tmp)
    return dest


def _remove(root: Path) -> None:
    for p in root.rglob("*"):
        if p.is_file():
            os.chmod(p, stat.S_IWRITE)
    shutil.rmtree(root, ignore_errors=True)


def load(profile: ProjectProfile) -> Reference | None:
    """Referencia lista para usarse, o None si el proyecto no declara diseño. Un diseño declarado que no se puede leer es
    un error: construir sin él, en silencio, sería peor."""
    d = profile.design
    if not d.source:
        return None
    source = profile.root_path / d.source
    if not source.is_dir():
        raise OrqError(f"el diseño de referencia no está en {source}: clónalo ahí o corrige design.source")
    commit = resolve_commit(source, d.ref)
    ref = Reference(_export(profile, source, commit), d.ref, commit)
    files = sorted(p.relative_to(ref.root).as_posix() for p in ref.root.rglob("*") if p.is_file())
    images = [f for f in files if f.lower().endswith(IMAGES)]
    ref.docs = [f for f in files if f not in images]
    if d.index:
        _read_index(profile, ref, images)
    else:
        for img in images:
            for sid in ids_in(img.rsplit("/", 1)[-1], profile):
                ref.screens.setdefault(sid, Screen(sid)).images.append(img)
    return ref


def _read_index(profile: ProjectProfile, ref: Reference, images: list[str]) -> None:
    """Una pantalla por línea: su id y las imágenes que le tocan. Vale una tabla Markdown, un CSV o una lista."""
    index = profile.design.index
    file = ref.root / index
    if not file.is_file():
        raise OrqError(f"design.index ({index}) no está en esa versión del diseño o no entra en design.paths")
    base = index.rsplit("/", 1)[0] + "/" if "/" in index else ""
    known = set(images)
    for line in file.read_text(encoding="utf-8", errors="replace").splitlines():
        ids = ids_in(line, profile)
        if not ids:
            continue
        cited = [m.group(0).replace("\\", "/").removeprefix("./") for m in IMAGE_TOKEN.finditer(line)]
        found = []
        for c in cited:
            hit = next((x for x in (c, base + c) if x in known), None)
            if hit:
                found.append(hit)
            else:
                ref.problems.append(f"{ids[0]}: el índice cita {c} y no está en la versión {ref.ref}")
        screen = ref.screens.setdefault(ids[0], Screen(ids[0], _label(line, profile)))
        screen.images += [f for f in found if f not in screen.images]


def _label(line: str, profile: ProjectProfile) -> str:
    """Nombre legible de la pantalla: la primera celda que no es el id ni una imagen."""
    text = IMAGE_TOKEN.sub("", re.sub(profile.design.screen_pattern, "", line, flags=re.I))
    cells = [c.strip(" `*-:·") for c in re.split(r"[|;\t]", text)]
    return next((c for c in cells if c), "")[:80]


# ---------------------------------------------------------------- pantallas de una tarea

def ids_in(text: str, profile: ProjectProfile) -> list[str]:
    pattern = profile.design.screen_pattern
    if not pattern or not text:
        return []
    return list(dict.fromkeys(m.group(0).upper() for m in re.finditer(pattern, text, re.I)))


def components(profile: ProjectProfile) -> list[Component]:
    names = profile.design.components
    return [c for c in profile.components if (c.name in names if names else c.kind in UI_KINDS)]


def touched(profile: ProjectProfile, files: list[str]) -> list[Component]:
    """Componentes de interfaz cuyo código (no pruebas ni infraestructura) cambia el plan."""
    out = []
    for c in components(profile):
        prefix = "" if c.path == "." else f"{c.path}/"
        if any(f.startswith(prefix) and not is_test(f) and not is_infra(f) for f in files):
            out.append(c)
    return out


def unlisted(requirement: str, plan: dict, profile: ProjectProfile) -> list[str]:
    """Lo que el planificador puede corregir: pantallas del requerimiento que el plan no lista."""
    if not profile.design.source:
        return []
    listed = {s.upper() for s in plan.get("screens", [])}
    listed |= {str(t.get("id", "")).upper() for t in plan.get("traces", []) if t.get("how") == "out_of_scope"}
    return [f"{s}: la pantalla está en el requerimiento y el plan no la lista en `screens`"
            for s in ids_in(requirement, profile) if s not in listed]


def warnings(plan: dict, profile: ProjectProfile, ref: Reference | None) -> list[str]:
    """Lo que nadie puede dar por bueno: pantallas sin referencia y cambios de interfaz sin pantallas declaradas."""
    if ref is None:
        return []
    screens = [s.upper() for s in plan.get("screens", [])]
    out = [f"{s}: sin imagen de referencia en el diseño {ref.ref}" for s in screens if not ref.images(s)]
    if not screens:
        out += [f"el plan cambia {c.name} y no lista pantallas en `screens`: no se comparará con el diseño"
                for c in touched(profile, plan.get("files", []))]
    return out


def blocked_write(profile: ProjectProfile, changed: list[str]) -> list[str]:
    source = profile.design.source
    return [f"{f}: es el diseño de referencia y ninguna tarea lo cambia" for f in changed
            if source and (f == source or f.startswith(source + "/"))]


# ---------------------------------------------------------------- capturas de lo construido

def capture_env(screens: list[str], widths: list[int], out: Path) -> dict[str, str]:
    return {"ORQ_SCREENS": ",".join(screens), "ORQ_WIDTHS": ",".join(map(str, widths)), "ORQ_OUT": str(out)}


def captures(out: Path, screen: str) -> list[Path]:
    """Imágenes que el comando `capture` dejó de esa pantalla: `<id>.png` o `<id>-<lo que sea>.png`."""
    name = re.compile(re.escape(screen) + r"(?:[-_.][^/\\]*)?", re.I)
    return sorted(p for p in out.iterdir() if p.suffix.lower() in IMAGES and name.fullmatch(p.stem)) if out.is_dir() else []


def batches(screens: list[str]) -> list[list[str]]:
    return [screens[i:i + SCREENS_PER_CALL] for i in range(0, len(screens), SCREENS_PER_CALL)]
