"""Diseño de referencia: versión fija, plan ligado a pantallas y comparación de lo construido (ADR 0040)."""
import contextlib
import sys
from pathlib import Path

import pytest
from conftest import git, make_profile, plan, writer
from pydantic import ValidationError
from rich.console import Console

from orquestador import capture_flow, code_graph, design, paths, prompts
from orquestador.cli import main
from orquestador.errors import OrqError
from orquestador.graph import resume, start
from orquestador.init import DefaultsAsker, run_init
from orquestador.permissions import grant_for, with_dirs
from orquestador.profile import Commands, Component, Design, ProjectProfile, load, save
from orquestador.runner import AgentCall, ClaudeRunner

REAL_SYNC = code_graph.sync  # el conftest lo sustituye en cada prueba
PNG = b"\x89PNG\r\n\x1a\n"
OK = {"approved": True, "summary": "igual", "findings": [], "by_spec": [],
      "reviewed": ["SCR-1-1440.png", "SCR-1-360.png"]}
CAPTURE = "ok"


def differs(message="falta el buscador", severity="major"):
    return {**OK, "approved": severity == "minor", "summary": "difiere",
            "findings": [{"severity": severity, "file": "SCR-1", "message": message, "confirmed": True}]}


@pytest.fixture
def proto(repo) -> Path:
    """Repo del diseño dentro de la raíz del proyecto, con una versión etiquetada y trabajo posterior."""
    root = repo / "prototipo"
    (root / "entrega").mkdir(parents=True)
    (root / "src").mkdir()
    (root / "src" / "app.js").write_text("codigo del prototipo", encoding="utf-8")
    (root / "entrega" / "lista-360.png").write_bytes(PNG + b"v1")
    (root / "entrega" / "ficticia.pem").write_text("sin valor", encoding="utf-8")
    (root / "entrega" / "indice.md").write_text(
        "| Id | Pantalla | Imagen |\n|---|---|---|\n| SCR-1 | Lista | `lista-360.png` |\n| SCR-2 | Detalle | |\n"
        "| SCR-3 | Alta | alta-360.png |\n", encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "v1")
    git(root, "tag", "v1")
    (root / "entrega" / "lista-360.png").write_bytes(PNG + b"v2")
    git(root, "commit", "-q", "-am", "v2")
    (repo / ".gitignore").write_text("prototipo/\nnode_modules/\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "ignora el prototipo")
    return root


def spec(**kw) -> Design:
    return Design(**{"source": "prototipo", "ref": "v1", "paths": ["entrega"], "index": "entrega/indice.md",
                     "screen_pattern": r"SCR-\d+", "preflight_screen": "SCR-1", **kw})


@pytest.fixture
def designed(ctx_factory, proto, monkeypatch):
    """Contexto con diseño declarado y un adaptador simulado para las pruebas del grafo."""
    def make(scripts=None, capture=CAPTURE, retries=1, merge=False, **kw):
        user_scripts = scripts or {}
        # Convert any screen string to a compliant screen dict
        def make_compliant_screens(screens):
            out = []
            for s in screens:
                if isinstance(s, dict):
                    out.append(s)
                elif isinstance(s, str):
                    out.append({
                        "id": s,
                        "route": "/" + s.lower().replace("_", "-"),
                        "state": "default",
                        "widths": [360, 1440],
                        "axe": False
                    })
            return out

        # Deep copy or update screens in user_scripts
        final_scripts = {}
        for role, stub in {"planner": plan(files=["app.py"], screens=["SCR-1"]), "implementer": writer("app.py"),
                           "visual": OK, **user_scripts}.items():
            if isinstance(stub, dict) and "screens" in stub:
                stub = {**stub, "screens": make_compliant_screens(stub["screens"])}
            final_scripts[role] = stub

        ctx = ctx_factory(final_scripts)
        comp = Component(name="web", path=".", kind="frontend",
                         commands=Commands(capture="fixture-capture" if capture else None,
                                           e2e=f'"{sys.executable}" -c "print(\'1 passed\')"'))
        p = ctx.profile
        ctx.profile = p.model_copy(update={
            "components": [comp], "design": spec(**kw), "gates": p.gates.model_copy(update={"max_retries": retries}),
            "quality": p.quality.model_copy(update={"viewports": [360, 1440]}),
            "workspace": p.workspace.model_copy(update={"merge_on_close": merge})})
        save(ctx.profile)

        def preflight(profile, ref):
            if not capture:
                raise OrqError("falta capture")
            return {".": git(profile.root_path, "rev-parse", "HEAD").strip()}

        def take(profile, cwd, plan_, changed, out):
            if capture == "error":
                raise OrqError("código 3")
            if capture == "missing":
                raise OrqError("no dejó imagen")
            if capture == "mutates":
                (cwd / "app.py").write_text("otra cosa", encoding="utf-8")
            built = {}
            for case in plan_["screens"]:
                built[case["id"]] = []
                for w in sorted(case["widths"], key=str):
                    shot = out / f"{case['id']}-{w}.png"
                    shot.write_bytes(PNG)
                    built[case["id"]].append(shot.as_posix())
            return built

        monkeypatch.setattr(capture_flow, "preflight", preflight)
        monkeypatch.setattr(capture_flow, "capture_task", take)
        return ctx
    return make


def run(ctx, mode="full", requirement="cambia SCR-1", tid="D1"):
    ctx.db.create_task(tid, "demo", "t", requirement, mode)
    return start(ctx, tid)


def approve(ctx, res):
    return resume(ctx, "D1", {"decision": "approve", "hash": res["gate"]["hash"][:8], "by": "persona"})


def roles(ctx):
    return [c.role for c in ctx.runner.calls]


def call_of(ctx, role):
    return next(c for c in ctx.runner.calls if c.role == role)


# ---------------------------------------------------------------- versión fija

def test_v01_reads_the_tagged_version_not_the_live_folder(designed):
    ref = design.load(designed().profile)
    assert (ref.root / "entrega/lista-360.png").read_bytes() == PNG + b"v1"
    assert not (ref.root / "src").exists()  # el código no se declara, no se entrega
    assert not (ref.root / "entrega/ficticia.pem").exists()  # ruta secreta


def test_v02_a_branch_is_rejected_even_if_it_looks_like_a_hash(designed, proto):
    git(proto, "branch", "abc1234")
    for ref in ("main", "abc1234", "no-existe"):
        with pytest.raises(OrqError, match="design.ref"):
            design.load(designed(ref=ref).profile)


def test_v03_a_commit_works(designed, proto):
    head = git(proto, "rev-parse", "HEAD").strip()
    ref = design.load(designed(ref=head[:10]).profile)
    assert ref.commit == head and (ref.root / "entrega/lista-360.png").read_bytes() == PNG + b"v2"


def test_v04_two_versions_do_not_mix_and_the_export_is_reused(designed, proto):
    a = design.load(designed().profile)
    b = design.load(designed(ref=git(proto, "rev-parse", "HEAD").strip()).profile)
    assert a.root != b.root and design.load(designed().profile).root == a.root
    assert not list(paths.design_dir("demo").glob("tmp-*"))


def test_v05_an_unreadable_design_stops_the_task_before_spending(designed):
    for kw in ({"source": "otra"}, {"paths": ["no-existe"]}, {"index": "entrega/otro.md"}):
        with pytest.raises(OrqError):
            design.load(designed(**kw).profile)
    ctx = designed(source="otra")
    with contextlib.suppress(OrqError):
        run(ctx)
    assert ctx.db.task("D1")["status"] == "failed" and roles(ctx) == []


# ---------------------------------------------------------------- pantallas

def test_p01_index_links_screens_and_reports_what_is_missing(designed):
    ref = design.load(designed().profile)
    assert ref.images("scr-1") == ["entrega/lista-360.png"] and ref.screens["SCR-1"].label == "Lista"
    assert ref.images("SCR-2") == [] and "alta-360.png" in ref.problems[0]


def test_p02_without_index_the_id_comes_from_the_file_name(designed, proto):
    (proto / "entrega" / "SCR-7-360.png").write_bytes(PNG)
    git(proto, "add", "-A")
    git(proto, "commit", "-q", "-m", "v3")
    ref = design.load(designed(index="", ref=git(proto, "rev-parse", "HEAD").strip()).profile)
    assert ref.images("SCR-7") == ["entrega/SCR-7-360.png"] and list(ref.screens) == ["SCR-7"]


def test_p03_planner_gets_one_chance_to_list_the_screen(designed):
    ctx = designed({"planner": plan(files=["app.py"], screens=[])})
    res = run(ctx, "supervised")
    assert roles(ctx).count("planner") == 2
    assert any("SCR-1" in w for w in res["gate"]["warnings"])


def test_p04_screen_without_reference_is_warned_never_approved(designed):
    ctx = designed({"planner": plan(files=["app.py"], screens=["SCR-2"])})
    res = run(ctx, "supervised", "cambia SCR-2")
    assert any("SCR-2: sin imagen de referencia" in w for w in res["gate"]["warnings"])
    with pytest.raises(OrqError, match="contrato de diseño"):
        approve(ctx, res)
    assert "visual" not in roles(ctx)


def test_p05_captures_do_not_confuse_similar_ids(tmp_path):
    folder = tmp_path / "capturas"
    folder.mkdir()
    for n in ("SCR-1.png", "scr-1-360.jpg", "SCR-10-360.png", "SCR-1.txt"):
        (folder / n).write_bytes(b"x")
    assert {f.name for f in design.captures(folder, "SCR-1")} == {"SCR-1.png", "scr-1-360.jpg"}


# ---------------------------------------------------------------- agentes y permisos

def test_a01_each_role_sees_only_its_part(designed):
    ctx = designed()
    assert run(ctx)["status"] == "done"
    assert "SCR-2: Detalle" in call_of(ctx, "planner").prompt
    impl = call_of(ctx, "implementer")
    assert "lista-360.png" in impl.prompt and "SCR-2" not in impl.prompt and impl.grant.dirs
    for c in ctx.runner.calls:
        if c.role in ("reviewer", "security", "po"):
            assert "Diseño de referencia" not in c.prompt and not c.grant.dirs


def test_a02_reference_is_read_only_and_the_live_folder_is_closed(designed, tmp_path):
    p = designed().profile
    g = with_dirs(grant_for("implementer", p), [tmp_path])
    rule = next(r for r in g.allowed if r.startswith("Read(//"))
    assert rule.endswith("/**)") and "\\" not in rule
    assert rule.replace("Read", "Write") in g.disallowed and rule.replace("Read", "Edit") in g.disallowed
    assert "Read(./prototipo/**)" in g.disallowed
    declared = p.model_copy(update={"corpus": ["prototipo/spec"]})
    assert "Read(./prototipo/**)" not in grant_for("po", declared).disallowed


def test_a03_visual_reads_and_never_writes(designed, tmp_path):
    g = with_dirs(grant_for("visual", designed().profile), [tmp_path])
    argv = ClaudeRunner(sys.executable).argv(AgentCall("visual", "p", "s", tmp_path, g, "m", {}), tmp_path / "s.md")
    assert argv[argv.index("--add-dir") + 1] == str(tmp_path.resolve())
    assert not {"Write", "Edit", "Bash"} & set(g.tools)


def test_a04_no_task_changes_the_reference(designed):
    p = designed().profile
    assert design.blocked_write(p, ["prototipo/entrega/x.png", "prototipo2/a", "app.py"]) == [
        "prototipo/entrega/x.png: es el diseño de referencia y ninguna tarea lo cambia"]


def test_a05_code_map_skips_the_reference(designed, monkeypatch):
    seen = []

    @contextlib.contextmanager
    def spy(root, lines):
        seen.extend(lines)
        yield

    failed = type("P", (), {"returncode": 1, "stderr": "x", "stdout": ""})
    monkeypatch.setattr(code_graph, "_temporary_ignore", spy)
    monkeypatch.setattr(code_graph, "_run", lambda *a, **k: failed)
    p = designed().profile
    with pytest.raises(OrqError):
        REAL_SYNC(p.model_copy(update={"code_graph": p.code_graph.model_copy(update={"enabled": True})}))
    assert "prototipo/" in seen


# ---------------------------------------------------------------- comparación

def test_c01_matching_screen_closes_with_evidence(designed):
    res = run(designed())
    v = res["values"]["visual"]
    assert res["status"] == "done" and v["ok"] and v["ref"] == "v1"
    assert [Path(b).name for b in v["compared"][0]["built"]] == ["SCR-1-1440.png", "SCR-1-360.png"]
    text = "".join(f.read_text(encoding="utf-8") for f in paths.evidence_dir("demo").rglob("*.md"))
    assert "## Diseño (v1)" in text and "SCR-1: 2 captura(s)" in text


def test_c02_serious_difference_returns_to_the_implementer(designed):
    ctx = designed({"visual": lambda call: differs() if roles(ctx).count("visual") == 1 else OK})
    res = run(ctx)
    assert res["status"] == "done" and res["values"]["visual"]["ok"]
    impl = [c for c in ctx.runner.calls if c.role == "implementer"]
    assert len(impl) == 2 and "falta el buscador" in impl[1].prompt
    assert Path(res["values"]["visual"]["out"]).name == "v2"


def test_c03_exhausted_retries_reach_the_close_with_the_difference(designed):
    ctx = designed({"visual": differs()})
    res = approve(ctx, run(ctx, "supervised"))
    assert res["gate"]["gate"] == "CIERRE"
    assert any(w.startswith("diseño: SCR-1: falta el buscador") for w in res["gate"]["warnings"])
    assert roles(ctx).count("visual") == 2


def test_c04_full_does_not_merge_a_screen_that_differs(designed):
    res = run(designed({"visual": differs()}, merge=True))
    assert res["gate"]["gate"] == "CIERRE" and "diseño" in res["gate"]["reason"]


def test_c05_full_without_merge_closes_and_leaves_it_in_the_backlog(designed):
    ctx = designed({"visual": differs()})
    assert run(ctx)["status"] == "done"
    rows = ctx.db.conn.execute("SELECT title, detail FROM backlog").fetchall()
    assert any(r["title"].startswith("Diseño por revisar") and "buscador" in r["detail"] for r in rows)


def test_c06_minor_differences_block_auto_merge_without_reassignment(designed):
    ctx = designed({"visual": {**differs("4 px de más", "minor"), "by_spec": ["SCR-1: la spec quita el filtro"]}}, merge=True)
    res = run(ctx)
    assert res["gate"]["gate"] == "CIERRE" and not res["values"]["visual"]["ok"] and roles(ctx).count("implementer") == 1


def test_unconfirmed_major_with_missing_comparison_is_not_sent_to_implementation(designed):
    review = {**differs(), "reviewed": ["SCR-1-360.png"]}
    review["findings"][0]["confirmed"] = False
    ctx = designed({"visual": review}, merge=True)
    closed = run(ctx)
    assert closed["gate"]["gate"] == "CIERRE"
    assert ["SCR-1-1440.png: comparación no acreditada"] == closed["values"]["visual"]["pending"]
    assert roles(ctx).count("implementer") == 1


@pytest.mark.parametrize(("script", "expected"), [("error", "código 3"), ("missing", "no dejó imagen")])
def test_c07_capture_that_fails_or_leaves_nothing_is_not_a_pass(designed, script, expected):
    ctx = designed(capture=script, retries=0)
    with pytest.raises(OrqError, match=expected):
        run(ctx)
    assert roles(ctx).count("implementer") == 1 and "visual" not in roles(ctx)


def test_c08_capture_cannot_change_what_was_reviewed(designed):
    ctx = designed(capture="mutates", retries=0)
    with pytest.raises(OrqError, match="diff revisado"):
        run(ctx)
    assert "visual" not in roles(ctx)


def test_c09_without_capture_command_it_says_so(designed):
    ctx = designed(capture=None, merge=True)
    res = run(ctx)
    assert res["status"] == "waiting_gate" and res["gate"]["gate"] == "CIERRE"
    assert any("capture" in w for w in res["gate"]["warnings"])
    assert "visual" not in roles(ctx)
    assert roles(ctx).count("implementer") == 1


def test_c10_many_screens_go_in_groups():
    assert [len(g) for g in design.batches([str(i) for i in range(9)])] == [4, 4, 1]


# ---------------------------------------------------------------- sin diseño, perfil y CLI

def test_n01_without_design_nothing_changes(ctx_factory):
    ctx = ctx_factory({"planner": plan(), "implementer": writer()})
    res = run(ctx)
    assert res["status"] == "done" and res["values"]["visual"] is None and "visual" not in roles(ctx)
    assert not any(c.grant.dirs or "Diseño de referencia" in c.prompt for c in ctx.runner.calls)


@pytest.mark.parametrize("kw", [{"ref": ""}, {"paths": []}, {"screen_pattern": ""}, {"source": "../x"}, {"paths": ["C:/x"]},
                                {"paths": ["."]}, {"screen_pattern": "("}, {"screen_pattern": "x*"}, {"ref": "--exec"}])
def test_n02_incomplete_or_unsafe_block_is_rejected(kw):
    with pytest.raises(ValidationError):
        spec(**kw)


def test_n03_block_is_checked_against_the_profile_and_survives_saving(designed, repo):
    p = make_profile(repo)
    for extra in ({"design": spec(components=["otro"]).model_dump()},
                  {"design": spec().model_dump(), "components": [{"name": "proto", "path": "prototipo/src"}]}):
        with pytest.raises(ValidationError):
            ProjectProfile.model_validate({**p.model_dump(), **extra})
    assert load(paths.profile_path(designed().profile.slug)).design == spec()


def test_n04_edited_plan_keeps_its_screens():
    case = {"id": "SCR-1", "route": "/list", "state": "lista", "widths": [360], "axe": False}
    assert prompts.normalize_plan(plan(screens=[{**case, "id": "scr-1"}]))["screens"] == [case]


def test_n05_cli_shows_screens_and_what_is_missing(designed, capsys):
    designed(capture=None)
    assert main(["design", "--project", "demo"]) == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "con imagen 1" in out and "sin imagen 2" in out and "capture" in out and "alta-360.png" in out


def test_n06_init_asks_for_the_design_and_does_not_build_it(proto, repo):
    web = repo / "web"
    web.mkdir()
    for folder in (web, proto):
        (folder / "package.json").write_text('{"dependencies": {"react": "19"}, "scripts": {"test": "x"}}', encoding="utf-8")
    p = run_init(repo, DefaultsAsker({
        "Carpeta del diseño": "prototipo", "Etiqueta o commit del diseño": "v1", "Qué se toma de esa versión": "entrega",
        "Archivo que liga": "entrega/indice.md", "Expresión regular de los ids de pantalla": r"SCR-\d+",
        "ID de la pantalla conocida": "SCR-1", "Comando que captura las pantallas de web": "npm run captura",
        "Motor de agentes": "fake"}), Console(quiet=True))
    assert p.design == spec() and [c.path for c in p.components if c.path.startswith("prototipo")] == []
    assert next(c for c in p.components if c.path == "web").commands.capture == "npm run captura"
    assert not any("prototipo" in c or "captura" in c for c in p.permissions.allowed_commands)
