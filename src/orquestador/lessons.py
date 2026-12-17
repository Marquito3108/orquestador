"""Lecciones por proyecto (ADR 0021): reglas generales que salieron de errores reales de los agentes.

Cuando el revisor rechaza un cambio, puede dejar en `lessons` la regla que habría evitado el error en cualquier tarea
del proyecto (no el detalle de esa tarea). Una persona también puede agregarlas (`orq lessons add`). Las más recientes
entran al system prompt del planificador, de los escritores y del revisor. Viven en ORQ_HOME, nunca en el proyecto.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from . import paths

MAX_CHARS = 240        # una lección es una regla, no un informe
MAX_STORED = 200       # se conservan las más recientes
IN_PROMPT = 10         # cuántas entran al prompt
LESSON_ROLES = ("planner", "implementer", "tester", "e2e", "devops", "reviewer")


def _file(slug: str) -> Path:
    d = paths.home() / "lessons"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{slug}.jsonl"


def _key(text: str) -> str:
    return re.sub(r"[\W\d_]+", " ", text.lower()).strip()


def all_(slug: str) -> list[dict]:
    f = _file(slug)
    if not f.is_file():
        return []
    out = []
    for line in f.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def add(slug: str, texts: list[str], origin: str) -> list[str]:
    """Guarda las lecciones nuevas (sin repetir) y devuelve las que entraron."""
    rows = all_(slug)
    seen = {_key(r["text"]) for r in rows}
    added = []
    for t in texts:
        t = " ".join(str(t).split())[:MAX_CHARS]
        k = _key(t)
        if len(k) < 12 or k in seen:  # vacías, triviales o repetidas
            continue
        seen.add(k)
        rows.append({"text": t, "origin": origin, "ts": datetime.now().isoformat(timespec="seconds")})
        added.append(t)
    if added:
        rows = rows[-MAX_STORED:]
        _file(slug).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return added


def clear(slug: str) -> int:
    n = len(all_(slug))
    _file(slug).write_text("", encoding="utf-8")
    return n


def prompt_block(slug: str, role: str) -> str:
    if role not in LESSON_ROLES:
        return ""
    rows = all_(slug)[-IN_PROMPT:]
    if not rows:
        return ""
    return ("\n\n## Lecciones de este proyecto\nErrores que un agente ya cometió aquí. Evítalos; si el plan o la spec "
            "dicen otra cosa, mandan ellos.\n" + "\n".join(f"- {r['text']}" for r in rows))
