"""ADR. Hay dos almacenes:

- `docs/adr/` de este repo: decisiones de diseño del propio orquestador (`AdrStore.orchestrator()`).
- `docs/adr/` de cada repo del proyecto: decisiones que el orquestador toma al trabajar en ese proyecto (ADR 0036).
  Viajan con `git clone`. `ORQ_HOME` no guarda ADR de proyecto.

Una sola serie de números por proyecto: el siguiente es el máximo visto en todos los repos (rama base) más uno, y se
reserva en `orq.db` para que dos tareas concurrentes en worktrees distintos no lo repitan. Un ADR no se reescribe: solo
cambia su estado; reemplazar una decisión es un ADR nuevo que declara a cuál sustituye.

El parser acepta la línea de estado tal como la escriben las personas: `- Estado: x`, `Estado: x` o `**Estado**: x`,
con o sin texto después. Al escribir, el orquestador usa siempre `- Estado: x`.
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from . import paths
from .errors import OrqError
from .profile import Component, ProjectProfile, slugify

STATUSES = ("propuesto", "aceptado", "rechazado", "sustituido")
NAME = re.compile(r"^(\d{4})-[a-z0-9-]+\.md$")
STATUS_LINE = re.compile(r"^(?P<pre>[ \t]*-?[ \t]*\**Estado\**[ \t]*:[ \t]*\**)(?P<status>[a-záéíóú]+)(?P<post>.*)$",
                         re.M | re.I)
SUPERSEDES_LINE = re.compile(r"^[ \t]*-?[ \t]*Sustituye a:[ \t]*0*(\d+)", re.M | re.I)
TITLE_LINE = re.compile(r"^#\s+(?:ADR\s*)?(?:\d{4}\s*[.:·-]\s*)?(?:ADR\s*\d{4}\s*[.:·-]\s*)?(.+?)\s*$", re.M | re.I)
# El planificador a veces mete el número en el título ("ADR 0092: …", "0092 Responsable…"). El orquestador ya
# pone el número en el archivo y en el encabezado: si no se quita, queda duplicado. Un número que es parte del nombre
# ("2FA obligatorio", "3 capas") se conserva: solo se quita con la marca ADR, con cuatro cifras que empiezan en 0, o
# seguido de un separador ("92: …").
_TITLE_PREFIX = re.compile(
    r"^(?:ADR[\s._-]*\d{1,4}(?!\w)|0\d{3}(?!\w)|\d{1,4}(?=\s*[.:·\-–]\s+\D))"
    r"(?:\s*\([^)]*\))?(?:\s*(?:propuesto|aceptado|rechazado|sustituido)\b)?\s*[.:·\-–]?\s*",
    re.I,
)


@dataclass
class Adr:
    number: int
    title: str
    status: str
    path: Path            # ruta del archivo (en el repo, en la rama base, o en el almacén del orquestador)
    component: str = "."  # ruta del componente-repo que lo guarda ("." = el repo raíz o el almacén del orquestador)
    rel: str = ""         # ruta relativa a la raíz del proyecto (vacía en los ADR del orquestador)
    supersedes: int | None = None


def parse(text: str, fallback_title: str = "") -> tuple[str, str, int | None]:
    """(título, estado, sustituye_a) de un ADR escrito por el orquestador o a mano."""
    m = TITLE_LINE.search(text)
    title = m.group(1).strip() if m else fallback_title
    st = STATUS_LINE.search(text)
    status = st.group("status").lower() if st else "?"
    sup = SUPERSEDES_LINE.search(text)
    return title, status, int(sup.group(1)) if sup else None


def set_status_text(text: str, status: str) -> str:
    """Cambia solo la palabra del estado y conserva el resto de la línea."""
    if status not in STATUSES:
        raise OrqError(f"estado de ADR inválido: {status}")
    if not STATUS_LINE.search(text):
        raise OrqError("el ADR no tiene línea de estado (`- Estado: ...`)")
    return STATUS_LINE.sub(lambda m: f"{m.group('pre')}{status}{m.group('post')}", text, count=1)


def render(number: int, title: str, context: str, decision: str, consequences: str = "", status: str = "propuesto",
           origin: str = "manual", supersedes: int | None = None) -> str:
    if status not in STATUSES:
        raise OrqError(f"estado de ADR inválido: {status}")
    meta = [f"- Estado: {status}", f"- Fecha: {date.today().isoformat()}", f"- Origen: {origin}"]
    if supersedes:
        meta.append(f"- Sustituye a: {supersedes:04d}")
    heading = clean_title(title)
    body = consequences.strip()
    return (f"# {number:04d}. {heading}\n\n" + "\n".join(meta) + "\n\n## Contexto\n\n" + context.strip()
            + "\n\n## Decisión\n\n" + decision.strip() + "\n\n## Consecuencias\n\n" + body + "\n")


def clean_title(title: str) -> str:
    """Título sin el número ni la marca ADR: el orquestador los pone al escribir."""
    text = (title or "").strip()
    for _ in range(3):
        nxt = _TITLE_PREFIX.sub("", text, count=1).strip()
        if nxt == text:
            break
        text = nxt
    return text or (title or "").strip() or "decision"


def file_name(number: int, title: str) -> str:
    return f"{number:04d}-{slugify(clean_title(title), 72)}.md"


def _read_dir(directory: Path, component: str = ".", rel_prefix: str = "") -> list[Adr]:
    if not directory.is_dir():
        return []
    out = []
    for p in sorted(directory.glob("*.md")):
        m = NAME.match(p.name)
        if not m:
            continue
        title, status, sup = parse(p.read_text(encoding="utf-8", errors="replace"), p.stem)
        out.append(Adr(int(m.group(1)), title, status, p, component, f"{rel_prefix}{p.name}", sup))
    return out


class AdrStore:
    """Una carpeta de ADR en disco. Es el almacén de diseño del orquestador y la forma de escribir dentro de un worktree."""

    def __init__(self, directory: Path, component: str = ".", rel_prefix: str = ""):
        self.dir = directory
        self.component = component
        self.rel_prefix = rel_prefix

    @classmethod
    def orchestrator(cls) -> "AdrStore":
        return cls(paths.orchestrator_adr_dir())

    def list(self) -> list[Adr]:
        return _read_dir(self.dir, self.component, self.rel_prefix)

    def next_number(self) -> int:
        return max((a.number for a in self.list()), default=0) + 1

    def create(self, title: str, context: str, decision: str, consequences: str = "", status: str = "propuesto",
               origin: str = "manual", supersedes: int | None = None, number: int | None = None) -> Adr:
        self.dir.mkdir(parents=True, exist_ok=True)
        n = number or self.next_number()
        path = self.dir / file_name(n, title)
        try:
            with open(path, "x", encoding="utf-8") as f:
                f.write(render(n, title, context, decision, consequences, status, origin, supersedes))
        except FileExistsError as e:
            raise OrqError(f"ya existe el ADR {n:04d} en {self.dir}") from e
        if supersedes:
            self.set_status(supersedes, "sustituido")
        return Adr(n, title, status, path, self.component, f"{self.rel_prefix}{path.name}", supersedes)

    def set_status(self, number: int, status: str) -> Adr:
        adr = next((a for a in self.list() if a.number == number), None)
        if adr is None:
            raise OrqError(f"no existe el ADR {number:04d} en {self.dir}")
        adr.path.write_text(set_status_text(adr.path.read_text(encoding="utf-8"), status), encoding="utf-8")
        adr.status = status
        return adr

    def summary(self, limit: int = 30) -> str:
        return summarize(self.list(), limit)


def summarize(adrs: list[Adr], limit: int = 30, with_component: bool = False) -> str:
    """Índice compacto para dar contexto a los agentes: solo lo vigente (aceptado o propuesto)."""
    items = [a for a in sorted(adrs, key=lambda a: a.number) if a.status in ("aceptado", "propuesto")][-limit:]
    return "\n".join(f"- ADR {a.number:04d} [{a.status}]" + (f" ({a.component})" if with_component and a.component != "." else "")
                     + f" {a.title}" for a in items)


# ---------------------------------------------------------------- ADR del proyecto (en sus repos)

@dataclass
class AdrLocation:
    component: str   # ruta del componente ("." = raíz del proyecto)
    name: str        # nombre del componente ("raíz" si es la raíz)
    root: Path       # carpeta del repo en el checkout del usuario
    rel: str         # `docs/adr` relativo a la raíz del PROYECTO (p. ej. `backend/docs/adr`)
    is_git: bool = False
    base: str = ""   # rama base de la que se lee el índice (vacía sin git)


def _git(cwd: Path, *args: str) -> str | None:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return proc.stdout if proc.returncode == 0 else None


def locations(profile: ProjectProfile) -> list[AdrLocation]:
    """Carpetas `docs/adr` del proyecto: una por componente-repo; sin componentes-repo, la de la raíz."""
    root = profile.root_path
    comps = [c for c in profile.components if c.repo] or [Component(name="raíz", path=".")]
    out = []
    for c in comps:
        repo = root if c.path == "." else root / c.path
        rel = profile.adr.dir if c.path == "." else f"{c.path}/{profile.adr.dir}"
        is_git = (repo / ".git").exists()
        base = ""
        if is_git:
            base = profile.workspace.base_branch or (_git(repo, "rev-parse", "--abbrev-ref", "HEAD") or "").strip()
            if base == "HEAD" or not base:
                base = ""
        out.append(AdrLocation(c.path, c.name if c.path != "." else "raíz", repo, rel, is_git, base))
    return out


def primary_location(profile: ProjectProfile) -> AdrLocation:
    locs = locations(profile)
    want = profile.adr.primary
    return next((l for l in locs if want and l.name == want), locs[0])


def _list_from_base(loc: AdrLocation, adr_dir: str) -> list[Adr] | None:
    """ADR tal como están en la rama base del repo (lo que viaja con git). None si no hay rama base utilizable."""
    if not loc.is_git or not loc.base:
        return None
    listing = _git(loc.root, "ls-tree", "--name-only", f"{loc.base}:{adr_dir}")
    if listing is None:
        return [] if _git(loc.root, "rev-parse", "--verify", "-q", loc.base) is not None else None
    out = []
    for name in sorted(listing.split()):
        m = NAME.match(name)
        if not m:
            continue
        text = _git(loc.root, "show", f"{loc.base}:{adr_dir}/{name}") or ""
        title, status, sup = parse(text, name[:-3])
        out.append(Adr(int(m.group(1)), title, status, loc.root / adr_dir / name, loc.component, f"{loc.rel}/{name}", sup))
    return out


class ProjectAdrs:
    """Los ADR de un proyecto: la unión de los `docs/adr` de sus repos, leída de la rama base de cada uno."""

    def __init__(self, profile: ProjectProfile):
        self.profile = profile
        self.locations = locations(profile)

    def list(self, from_worktree: bool = False) -> list[Adr]:
        out: list[Adr] = []
        for loc in self.locations:
            adrs = None if from_worktree else _list_from_base(loc, self.profile.adr.dir)
            if adrs is None:
                adrs = _read_dir(loc.root / self.profile.adr.dir, loc.component, f"{loc.rel}/")
            out += adrs
        return sorted(out, key=lambda a: (a.number, a.component))

    def max_number(self) -> int:
        """Máximo entre la rama base y la copia de trabajo: un ADR recién escrito y sin commit también cuenta."""
        return max((a.number for a in self.list() + self.list(from_worktree=True)), default=0)

    def next_number(self, db=None, task_id: str = "") -> int:
        """Siguiente número de la serie. Con `db`, queda reservado para esta tarea (ADR 0036)."""
        floor = self.max_number()
        if db is None:
            return floor + 1
        return db.reserve_adr_number(self.profile.slug, task_id, floor)

    def summary(self, limit: int = 30, component: str | None = None) -> str:
        adrs = self.list()
        if component is not None:
            keep = {component, primary_location(self.profile).component}
            adrs = [a for a in adrs if a.component in keep] or adrs
        return summarize(adrs, limit, with_component=len(self.locations) > 1)

    def unpushed(self) -> dict[str, int]:
        """Por componente: ADR que están en la rama base y no en su remoto. Es solo un aviso (ADR 0036)."""
        out = {}
        remote = self.profile.workspace.remote or "origin"
        for loc in self.locations:
            if not loc.is_git or not loc.base:
                continue
            upstream = f"{remote}/{loc.base}"
            if _git(loc.root, "rev-parse", "--verify", "-q", upstream) is None:
                continue
            diff = _git(loc.root, "log", "--name-only", "--pretty=format:", f"{upstream}..{loc.base}", "--",
                        self.profile.adr.dir)
            files = {ln.strip() for ln in (diff or "").splitlines() if ln.strip().endswith(".md")}
            if files:
                out[loc.name] = len(files)
        return out

    def describe(self) -> list[str]:
        """Líneas para `orq show` y `orq adr list`: dónde están, último número y qué falta por subir."""
        adrs = self.list()
        local = self.list(from_worktree=True)
        lines = [f"ADR del proyecto {self.profile.slug}:"]
        for loc in self.locations:
            mine = [a.number for a in adrs if a.component == loc.component]
            extra = {a.number for a in local if a.component == loc.component} - set(mine)
            last = f"último {max(mine):04d}" if mine else "sin ADR"
            if extra and loc.base:
                last += f", {len(extra)} sin commit"
            how = f"rama {loc.base}" if loc.base else ("sin rama base" if loc.is_git else "sin git: no viajan con clone")
            lines.append(f"  {loc.name}: {loc.root / self.profile.adr.dir}  ({last}; {how})")
        lines.append(f"  Siguiente número: {self.max_number() + 1:04d}")
        for name, n in self.unpushed().items():
            lines.append(f"  Aviso · {name}: {n} ADR en la rama base que no están en el remoto; otra máquina no los verá "
                         "hasta hacer push")
        return lines
