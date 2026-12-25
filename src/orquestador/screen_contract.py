"""Contrato JSON del plan de diseño. Acepta leer IDs de checkpoints anteriores."""
from __future__ import annotations

import re
from urllib.parse import urlsplit


def screen_id(item: object) -> str:
    value = item.get("id", "") if isinstance(item, dict) else item
    return value.strip().upper() if isinstance(value, str) else ""


def ids(plan: dict) -> list[str]:
    return [screen_id(item) for item in plan.get("screens", []) if screen_id(item)]


def valid_route(route: object) -> bool:
    if not isinstance(route, str) or not route.startswith("/") or route.startswith("//") or "\\" in route:
        return False
    if any(ch.isspace() or ord(ch) < 32 for ch in route):
        return False
    parsed = urlsplit(route)
    return not (parsed.scheme or parsed.netloc)


def validate(plan: dict, profile, ref) -> list[str]:
    errors = []
    seen = set()
    for screen in plan.get("screens", []):
        sid = screen_id(screen)
        if (not re.fullmatch(r"[A-Z0-9][A-Z0-9_.-]*", sid)
                or not re.fullmatch(profile.design.screen_pattern, sid, re.I)):
            errors.append(f"{sid or '(sin ID)'}: ID de pantalla inválido")
        if sid in seen:
            errors.append(f"{sid}: ID repetido")
        seen.add(sid)
        if not isinstance(screen, dict):
            errors.append(f"{sid}: faltan la ruta, el estado, los anchos y la decisión sobre axe")
            continue
        if not valid_route(screen.get("route")):
            errors.append(f"{sid}: indica una ruta local (p. ej. /clientes)")
        if not isinstance(screen.get("state"), str) or not screen["state"].strip():
            errors.append(f"{sid}: indica qué estado debe capturar el adaptador")
        widths = screen.get("widths")
        if (not isinstance(widths, list) or not widths
                or any(type(w) is not int or not 200 <= w <= 8000 for w in widths)
                or len(set(widths)) != len(widths)):
            errors.append(f"{sid}: indica anchos enteros únicos entre 200 y 8000 px")
        if type(screen.get("axe")) is not bool:
            errors.append(f"{sid}: declara axe como true (en alcance) o false (fuera de alcance)")
        elif profile.quality.require_axe and not screen["axe"]:
            errors.append(f"{sid}: la política del proyecto exige axe")
        if not ref.images(sid):
            errors.append(f"{sid}: sin imagen de referencia en el diseño {ref.ref}")
    return errors
