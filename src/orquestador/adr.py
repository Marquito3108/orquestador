"""ADR del orquestador. Hay dos almacenes, ambos propiedad del orquestador:

- `docs/adr/` de este repo: decisiones de diseño del propio orquestador.
- `<ORQ_HOME>/adr/<proyecto>/`: decisiones que el orquestador toma al trabajar en un proyecto.

El orquestador nunca lee ni escribe ADR dentro de los proyectos que orquesta. Un ADR no se reescribe: se crea en modo
exclusivo y solo cambia su estado; reemplazar una decisión es un ADR nuevo que declara a cuál sustituye.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from . import paths
from .errors import OrqError
from .profile import slugify

STATUSES = ("propuesto", "aceptado", "rechazado", "sustituido")
NAME = re.compile(r"^(\d{4})-[a-z0-9-]+\.md$")
STATUS_LINE = re.compile(r"^- Estado: (\S+)", re.M)


@dataclass
class Adr:
    number: int
    title: str
    status: str
    path: Path


class AdrStore:
    def __init__(self, directory: Path):
        self.dir = directory

    @classmethod
    def orchestrator(cls) -> "AdrStore":
        return cls(paths.orchestrator_adr_dir())

    @classmethod
    def for_project(cls, slug: str) -> "AdrStore":
        return cls(paths.project_adr_dir(slug))

    def list(self) -> list[Adr]:
        if not self.dir.is_dir():
            return []
        out = []
        for p in sorted(self.dir.glob("*.md")):
            m = NAME.match(p.name)
            if not m:
                continue
            text = p.read_text(encoding="utf-8")
            title = next((ln[2:].split(". ", 1)[-1].strip() for ln in text.splitlines() if ln.startswith("# ")), p.stem)
            st = STATUS_LINE.search(text)
            out.append(Adr(int(m.group(1)), title, st.group(1) if st else "?", p))
        return out

    def next_number(self) -> int:
        return max((a.number for a in self.list()), default=0) + 1

    def create(self, title: str, context: str, decision: str, consequences: str = "", status: str = "propuesto",
               origin: str = "manual", supersedes: int | None = None) -> Adr:
        if status not in STATUSES:
            raise OrqError(f"estado de ADR inválido: {status}")
        self.dir.mkdir(parents=True, exist_ok=True)
        n = self.next_number()
        path = self.dir / f"{n:04d}-{slugify(title)}.md"
        meta = [f"- Estado: {status}", f"- Fecha: {date.today().isoformat()}", f"- Origen: {origin}"]
        if supersedes:
            meta.append(f"- Sustituye a: {supersedes:04d}")
        body = (f"# {n:04d}. {title}\n\n" + "\n".join(meta) + "\n\n## Contexto\n\n" + context.strip() +
                "\n\n## Decisión\n\n" + decision.strip() + "\n\n## Consecuencias\n\n" + (consequences.strip() or "-") + "\n")
        with open(path, "x", encoding="utf-8") as f:
            f.write(body)
        if supersedes:
            self.set_status(supersedes, "sustituido")
        return Adr(n, title, status, path)

    def set_status(self, number: int, status: str) -> Adr:
        if status not in STATUSES:
            raise OrqError(f"estado de ADR inválido: {status}")
        adr = next((a for a in self.list() if a.number == number), None)
        if adr is None:
            raise OrqError(f"no existe el ADR {number:04d} en {self.dir}")
        text = adr.path.read_text(encoding="utf-8")
        adr.path.write_text(STATUS_LINE.sub(f"- Estado: {status}", text, count=1), encoding="utf-8")
        adr.status = status
        return adr

    def summary(self, limit: int = 30) -> str:
        """Índice compacto para dar contexto a los agentes (solo ADR del orquestador)."""
        items = [a for a in self.list() if a.status in ("aceptado", "propuesto")][-limit:]
        return "\n".join(f"- ADR {a.number:04d} [{a.status}] {a.title}" for a in items)
