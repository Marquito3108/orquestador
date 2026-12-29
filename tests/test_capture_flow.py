import json
import struct
import threading
import time
import zlib
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

import pytest
from conftest import git, make_profile

from orquestador import capture_flow, design, workspace
from orquestador.errors import OrqError
from orquestador.profile import Commands, Component, Design, Workspace


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    monkeypatch.setattr(capture_flow, "PREFLIGHT_WAIT_S", 0)


def _png(width):
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\0" * (width * 3 + 1))) + chunk(b"IEND", b""))


def test_missing_smoke_screen_is_not_a_successful_preflight(repo):
    p = make_profile(repo, components=[
        Component(name="web", path=".", kind="frontend", commands=Commands(capture="node capture.mjs"))])
    ref = design.Reference(repo, "v1", "abc", {"SCR-1": design.Screen("SCR-1", images=["ref.png"])})
    with pytest.raises(OrqError, match="design.preflight_screen"):
        capture_flow.preflight(p, ref)


@pytest.mark.parametrize("problem", [None, "other_checkout", "wrong_width", "missing", "legacy", "stale"])
def test_preflight_uses_committed_base_and_checks_every_capture(repo, tmp_path, monkeypatch, problem):
    (repo / "public").mkdir()
    (repo / "public" / "checkout.txt").write_text("base", encoding="utf-8")
    (repo / "capture.mjs").write_text("base adapter", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base adapter")
    base = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "switch", "-qc", "local-changes")
    (repo / "capture.mjs").write_text("otro adaptador", encoding="utf-8")
    git(repo, "commit", "-qam", "otro adaptador")
    alien = tmp_path / "alien"
    alien.mkdir()
    p = make_profile(repo, workspace=Workspace(isolation="worktree", base_branch="main"),
                     components=[Component(name="web", path=".", kind="frontend", commands=Commands(capture="node capture.mjs"))])
    p.design = Design(source="prototipo", ref="v1", paths=["entrega"], screen_pattern=r"SCR-\d+", preflight_screen="SCR-1")
    ref = design.Reference(alien, "v1", "abc", {"SCR-1": design.Screen("SCR-1", images=["ref.png"])})
    out = tmp_path / "out"
    out.mkdir()
    if problem == "stale":
        (out / "SCR-1-360.png").write_bytes(_png(360))

    def adapter(profile, workdir, comp, env):
        assert workdir != repo and (workdir / "capture.mjs").read_text(encoding="utf-8") == "base adapter"
        assert env["ORQ_CAPTURE_PREFLIGHT"] == "1"
        origin = env["ORQ_CAPTURE_ORIGIN"]
        rows = []
        if problem == "legacy":
            (out / "SCR-1-360.png").write_bytes(_png(360))
            return True, ""
        directory = alien if problem == "other_checkout" else workdir / "public"
        with ThreadingHTTPServer(("127.0.0.1", int(env["ORQ_PORT"])),
                                 partial(SimpleHTTPRequestHandler, directory=directory)) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                token = ""
                if problem != "other_checkout":
                    deadline = time.monotonic() + 5
                    while not Path(env["ORQ_CAPTURE_READY"]).is_file() and time.monotonic() < deadline:
                        threading.Event().wait(0.01)
                    with urlopen(origin + env["ORQ_CAPTURE_PROBE"], timeout=1) as response:
                        token = response.read().decode("ascii")
                for width in ([360] if problem == "missing" else [360, 1440]):
                    (out / f"SCR-1-{width}.png").write_bytes(_png(width + (problem == "wrong_width")))
                    rows.append({"id": "SCR-1", "width": width, "url": origin + "/known", "probe": token})
                (out / "orq-capture.json").write_text(json.dumps(rows), encoding="utf-8")
            finally:
                server.shutdown()
                worker.join()
        return True, ""

    monkeypatch.setattr(workspace, "run_capture", adapter)
    if problem:
        expected = {"other_checkout": "pertenencia", "wrong_width": "no mide", "missing": "faltan capturas",
                    "legacy": "pertenencia", "stale": "no está vacía"}
        with pytest.raises(OrqError, match=expected[problem]):
            capture_flow.preflight(p, ref, out=out)
    else:
        assert capture_flow.preflight(p, ref, out=out) == {".": base}
        assert (out / "SCR-1-1440.png").is_file()
    assert not list((repo / "public").glob("orq-probe-*"))
    assert git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1


def test_preflight_retries_a_slow_server_and_names_the_attempts_when_it_never_serves(repo, tmp_path, monkeypatch):
    (repo / "public").mkdir()
    (repo / "public" / "checkout.txt").write_text("base", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    p = make_profile(repo, workspace=Workspace(isolation="worktree", base_branch="main"),
                     components=[Component(name="web", path=".", kind="frontend", commands=Commands(capture="node capture.mjs"))])
    p.design = Design(source="prototipo", ref="v1", paths=["entrega"], screen_pattern=r"SCR-\d+", preflight_screen="SCR-1")
    ref = design.Reference(tmp_path, "v1", "abc", {"SCR-1": design.Screen("SCR-1", images=["ref.png"])})
    out = tmp_path / "out"
    out.mkdir()
    calls = []

    def never_serves(profile, workdir, comp, env):
        calls.append(env["ORQ_PORT"])
        (out / "resto.tmp").write_text("x", encoding="utf-8")
        return True, ""

    monkeypatch.setattr(workspace, "run_capture", never_serves)
    with pytest.raises(OrqError, match=r"pertenencia.*node capture\.mjs.*ORQ_CAPTURE_READY.*tras 3 intentos"):
        capture_flow.preflight(p, ref, out=out)
    assert len(calls) == 3
    assert git(repo, "worktree", "list", "--porcelain").count("worktree ") == 1
