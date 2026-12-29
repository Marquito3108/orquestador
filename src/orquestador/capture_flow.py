"""Captura reproducible: checkout fijado, origen verificado y evidencia por viewport."""
from __future__ import annotations

import json
import re
import secrets
import socket
import tempfile
import shutil
import threading
import time
import zlib
from pathlib import Path
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

from . import design, paths, workspace as ws
from .errors import OrqError
from .screen_contract import screen_id


PREFLIGHT_TRIES = 3
PREFLIGHT_WAIT_S = 2.0


class _NotServed(OrqError):
    """El comando de captura terminó y el servidor no sirvió la prueba de pertenencia: suele ser un arranque lento."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _png_width(file: Path) -> int:
    if file.is_symlink() or file.stat().st_size > 64 * 1024 * 1024:
        raise ValueError("archivo no admitido")
    with file.open("rb") as stream:
        if stream.read(8) != b"\x89PNG\r\n\x1a\n":
            raise ValueError("firma PNG inválida")
        width = 0
        image_data = False
        while True:
            length = stream.read(4)
            if len(length) != 4:
                raise ValueError("PNG truncado")
            size = int.from_bytes(length, "big")
            if size > 64 * 1024 * 1024:
                raise ValueError("chunk PNG demasiado grande")
            kind, data, crc = stream.read(4), stream.read(size), stream.read(4)
            if len(data) != size or len(crc) != 4 or zlib.crc32(kind + data) != int.from_bytes(crc, "big"):
                raise ValueError("chunk PNG incompleto o corrupto")
            if not width:
                if kind != b"IHDR" or size != 13 or not int.from_bytes(data[4:8], "big"):
                    raise ValueError("encabezado PNG inválido")
                width = int.from_bytes(data[:4], "big")
                if not width:
                    raise ValueError("ancho PNG inválido")
            if kind == b"IDAT" and size:
                image_data = True
            if kind == b"IEND":
                if size or not image_data or stream.read(1):
                    raise ValueError("contenido PNG inválido")
                return width


def _verify_images(out: Path, cases: list[dict], origin: str, token: str) -> dict[str, list[str]]:
    try:
        receipt = json.loads((out / "orq-capture.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise OrqError("falta orq-capture.json; el adaptador no acredita el origen de las capturas") from exc
    expected = {(c["id"], w): c for c in cases for w in c["widths"]}
    built = {c["id"]: [] for c in cases}
    seen = set()
    if not isinstance(receipt, list):
        raise OrqError("orq-capture.json debe ser una lista de capturas")
    for row in receipt:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or type(row.get("width")) is not int:
            raise OrqError("orq-capture.json contiene un ID o ancho inválido")
        sid, width = key = row["id"], row["width"]
        if key in seen or key not in expected:
            raise OrqError(f"captura duplicada o no pactada: {sid} a {width}px")
        actual_url = row.get("url")
        if not isinstance(actual_url, str) or not actual_url.startswith(origin + "/") or row.get("probe") != token:
            raise OrqError(f"{sid} a {width}px: no se acredita el servidor de este checkout")
        wanted = expected[key].get("route")
        if wanted and actual_url != origin + wanted:
            raise OrqError(f"{sid} a {width}px: se capturó {actual_url}, no la ruta pactada {wanted}")
        if wanted and row.get("state") != expected[key]["state"]:
            raise OrqError(f"{sid} a {width}px: el recibo no acredita el estado pactado")
        file = out / f"{sid}-{width}.png"
        try:
            if _png_width(file) != width:
                raise ValueError(f"el PNG no mide {width}px")
        except (OSError, ValueError) as exc:
            raise OrqError(f"{file.name}: {exc}") from exc
        seen.add(key)
        built[sid].append(file.as_posix())
    if missing := expected.keys() - seen:
        raise OrqError("faltan capturas: " + ", ".join(f"{sid} a {w}px" for sid, w in sorted(missing)))
    images = {f.name for f in out.iterdir() if f.suffix.lower() == ".png"}
    if images != {f"{sid}-{w}.png" for sid, w in expected}:
        raise OrqError("el adaptador dejó archivos PNG adicionales o con un nombre inválido")
    return {sid: sorted(files) for sid, files in built.items()}


def _capture(profile, workdir: Path, comp, cases: list[dict], out: Path, *, preflight=False) -> dict[str, list[str]]:
    if not comp.commands.capture:
        raise OrqError(f"{comp.name}: falta el comando capture en el perfil")
    if not cases or any(not re.fullmatch(r"[A-Z0-9][A-Z0-9_.-]*", c["id"]) or not c["widths"]
                        or any(type(w) is not int or not 200 <= w <= 8000 for w in c["widths"]) for c in cases):
        raise OrqError("captura sin pantallas o anchos válidos")
    if any(out.iterdir()):
        raise OrqError(f"la salida de captura no está vacía: {out}")
    checkout = (workdir / comp.path).resolve()
    static = (checkout / profile.design.capture_static_dir).resolve()
    if not static.is_relative_to(checkout) or not static.is_dir():
        raise OrqError(f"{comp.name}: capture_static_dir no existe dentro del checkout: {static}")
    token = secrets.token_hex(24)
    probe = static / f"orq-probe-{token}.txt"
    with probe.open("x", encoding="ascii") as marker:
        marker.write(token)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    stop, verified = threading.Event(), threading.Event()
    ready = out / ".orq-origin-ready"

    def check_origin():
        opener = build_opener(ProxyHandler({}), _NoRedirect())
        while not stop.is_set():
            try:
                with opener.open(f"{origin}/{probe.name}", timeout=0.5) as response:
                    if response.read(128) == token.encode("ascii"):
                        verified.set()
                        ready.touch()
                        return
            except OSError:
                pass
            stop.wait(0.1)

    watcher = threading.Thread(target=check_origin, daemon=True)
    env = {
        "ORQ_OUT": str(out.resolve()), "ORQ_SCREENS": ",".join(c["id"] for c in cases),
        "ORQ_WIDTHS": ",".join(map(str, sorted({w for c in cases for w in c["widths"]}))),
        "ORQ_CAPTURE_CASES": json.dumps(cases, ensure_ascii=False), "ORQ_CAPTURE_ORIGIN": origin,
        "ORQ_CAPTURE_PROBE": f"/{probe.name}", "ORQ_PORT": str(port), "PORT": str(port),
        "ORQ_CAPTURE_PREFLIGHT": "1" if preflight else "0",
        "ORQ_CAPTURE_READY": str(ready.resolve()),
    }
    watcher.start()
    try:
        ok, why = ws.run_capture(profile, workdir, comp, env)
        if not ok:
            raise OrqError(why)
        if not verified.is_set():
            raise _NotServed(
                f"{comp.name}: el servidor no sirvió la prueba de pertenencia al checkout en {origin}. "
                f"`{comp.commands.capture}` debe servir `{static.relative_to(checkout).as_posix()}` en ORQ_PORT "
                "y dejar ORQ_CAPTURE_READY cuando el servidor responda")
        return _verify_images(out, cases, origin, token)
    finally:
        stop.set()
        watcher.join(timeout=1)
        probe.unlink(missing_ok=True)


def _component(profile, files: list[str] | None = None):
    candidates = design.touched(profile, files or []) or design.components(profile)
    if len(candidates) != 1:
        raise OrqError("declara un componente de captura inequívoco en design.components")
    if not candidates[0].commands.capture:
        raise OrqError(f"{candidates[0].name}: falta el comando capture en el perfil")
    return candidates[0]


def capture_task(profile, workdir: Path, plan: dict, changed: list[str], out: Path) -> dict[str, list[str]]:
    return _capture(profile, workdir, _component(profile, plan.get("files") or changed),
                    [{**item, "id": screen_id(item)} for item in plan["screens"]], out)


def preflight(profile, ref: design.Reference, *, out: Path | None = None) -> dict[str, str]:
    if profile.workspace.isolation == "in_place":
        raise OrqError("las tareas de diseño requieren un worktree para usar la base verificada")
    comp = _component(profile)
    sid = profile.design.preflight_screen.strip().upper()
    if not sid or not ref.images(sid):
        raise OrqError("design.preflight_screen debe señalar una pantalla conocida con imagen en el diseño fijado")
    rel = comp.path if profile.workspace.isolation == "multi_repo" else "."
    source = profile.root_path / rel
    branch = profile.workspace.base_branch or ws.current_branch(source)
    commit = ws.git(source, "rev-parse", "--verify", f"{branch}^{{commit}}").strip()
    with tempfile.TemporaryDirectory(prefix="orq-design-") as temp:
        root = Path(temp)
        checkout = root / "base"
        dest = checkout / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        ws.git(source, "worktree", "add", "--detach", str(dest), commit)
        try:
            ws._link_dependencies(profile, checkout, [comp])
            out = out or paths.captures_dir(profile.slug, "preflight")
            for attempt in range(1, PREFLIGHT_TRIES + 1):
                try:
                    _capture(profile, checkout, comp, [{"id": sid, "widths": profile.quality.viewports or [360, 1440]}],
                             out, preflight=True)
                    break
                except _NotServed as exc:
                    if attempt == PREFLIGHT_TRIES:
                        raise OrqError(f"{exc} (tras {PREFLIGHT_TRIES} intentos)") from exc
                    time.sleep(PREFLIGHT_WAIT_S * attempt)
                    for leftover in out.iterdir():
                        shutil.rmtree(leftover) if leftover.is_dir() else leftover.unlink()
        finally:
            ws.unlink_links(checkout)
            ws.git(source, "worktree", "remove", "--force", str(dest))
    return {rel: commit}
