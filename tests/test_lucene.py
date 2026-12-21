"""ADR 0017: Lucene indexa solo los documentos declarados y esos trozos llegan al agente."""
import subprocess

import pytest
from pydantic import ValidationError

from orquestador import lucene_index, paths
from orquestador.errors import OrqError
from orquestador.graph import start
from orquestador.lucene_index import documents, search, source_query, sync
from orquestador.profile import ProjectProfile, save


def test_corpus_rejects_paths_outside_the_project():
    with pytest.raises(ValidationError, match="sin '\\.\\.'"):
        ProjectProfile(name="d", slug="d", root=".", architecture="monolito", corpus=["../secreto"])


def test_documents_skip_code_and_secrets(ctx_factory, repo):
    docs = repo / "docs"
    docs.mkdir()
    (docs / "spec.md").write_text("fuente de verdad\n", encoding="utf-8")
    (docs / "App.java").write_text("class App {}\n", encoding="utf-8")
    (docs / "secreto.md").write_text("TOKEN\n", encoding="utf-8")
    ctx = ctx_factory()
    perms = ctx.profile.permissions.model_copy(update={"secret_paths": [".env", "**/*.pem", "docs/secreto.md"]})
    ctx.profile = ctx.profile.model_copy(update={"corpus": ["docs", "app.py"], "permissions": perms})
    rels = [rel for rel, _ in documents(ctx.profile)]
    assert rels == ["docs/spec.md"]


def test_search_finds_the_spec_and_rebuilds_when_it_changes(ctx_factory, repo):
    docs = repo / "docs"
    docs.mkdir()
    spec = docs / "spec.md"
    spec.write_text("La fuente de verdad dice: usar el codigo HEX-77.\n", encoding="utf-8")
    ctx = ctx_factory()
    ctx.profile = ctx.profile.model_copy(update={"corpus": ["docs"]})
    save(ctx.profile)
    assert sync(ctx.profile) == ["docs/spec.md"]
    assert any("HEX-77" in hit["snippet"] for hit in search(ctx.profile, "codigo HEX-77"))
    spec.write_text("Ahora la fuente dice: usar el codigo HEX-88.\n", encoding="utf-8")
    assert any("HEX-88" in hit["snippet"] for hit in search(ctx.profile, "codigo HEX-88"))
    assert not any("HEX-77" in hit["snippet"] for hit in search(ctx.profile, "codigo HEX-77"))


def test_source_query_prefers_the_note_identifiers():
    q = source_query("¿Qué roles usan US-02b?", "REQ-090 no está en la solicitud",
                     "SEC-07 pide permiso real " + ("relleno " * 80) + " TOKEN-QUE-NO-DEBE-MANDAR")
    assert "US-02b" in q and "REQ-090" in q
    assert "TOKEN-QUE-NO-DEBE-MANDAR" not in q and "SEC-07" not in q
    assert q.index("US-02b") < q.index("roles")


def test_source_query_uses_the_ids_the_project_declares(ctx_factory):
    """ADR 0032: sin prefijos fijos de ningún proyecto. Si el perfil declara [trace], solo cuentan esos ids."""
    from orquestador.lucene_index import spec_ids
    from orquestador.profile import Traceability
    ctx = ctx_factory()
    assert spec_ids("ver UTF-8, ISO-27001 y SR-7.2") == ["SR-7.2"]  # genérico, sin normas conocidas
    ctx.profile.trace = Traceability(prefixes=["SR"])
    assert spec_ids("SR-7 y US-4", ctx.profile) == ["SR-7"]
    q = source_query("Duda", "", "Implementar SR-7 y US-4", ctx.profile)
    assert q.startswith("SR-7") and "US-4" not in q


def test_search_finds_text_past_the_old_200k_cut(ctx_factory, repo):
    docs = repo / "docs"
    docs.mkdir()
    (docs / "spec.md").write_text(("bloque de relleno sin la regla.\n" * 8000)
                                 + "Al final la fuente fija UNIQUE-TAIL-RULE.\n", encoding="utf-8")
    ctx = ctx_factory()
    ctx.profile = ctx.profile.model_copy(update={"corpus": ["docs"]})
    save(ctx.profile)
    hits = search(ctx.profile, "UNIQUE-TAIL-RULE")
    assert any("UNIQUE-TAIL-RULE" in hit["snippet"] for hit in hits)


def test_corpus_exclude_skips_declared_noise(ctx_factory, repo):
    docs = repo / "docs"
    (docs / "entrada").mkdir(parents=True)
    (docs / "spec.md").write_text("regla vigente HEX-77\n", encoding="utf-8")
    (docs / "entrada" / "viejo.md").write_text("regla vieja HEX-77\n", encoding="utf-8")
    ctx = ctx_factory()
    ctx.profile = ctx.profile.model_copy(update={"corpus": ["docs"], "corpus_exclude": ["docs/entrada/**"]})
    rels = [rel for rel, _ in documents(ctx.profile)]
    assert rels == ["docs/spec.md"]


def test_declared_spec_reaches_the_explorer(ctx_factory, repo):
    docs = repo / "docs"
    docs.mkdir()
    (docs / "spec.md").write_text("La fuente de verdad dice: usar el codigo HEX-77.\n", encoding="utf-8")
    (repo / "app.py").write_text("HEX-77 aparece en el codigo y no debe indexarse\n", encoding="utf-8")
    ctx = ctx_factory()
    ctx.profile = ctx.profile.model_copy(update={"corpus": ["docs", "app.py"]})
    save(ctx.profile)
    ctx.db.create_task("L1", "demo", "t", "donde quedo el codigo HEX-77", "verify")
    start(ctx, "L1")
    explorer = next(call for call in ctx.runner.calls if call.role == "explorer")
    assert "docs/spec.md" in explorer.prompt and "HEX-77" in explorer.prompt
    assert "app.py" not in explorer.prompt


# java_ready / prepare / _classpath / _java without a real JDK: the PATH and javac are faked.

def _fake_path(monkeypatch, *present):
    monkeypatch.setattr(lucene_index.shutil, "which",
                        lambda name: f"C:/jdk/bin/{name}.exe" if name in present else None)


@pytest.fixture
def lucene_tools(tmp_path, monkeypatch):
    """A fake tools/lucene tree: jars already downloaded, OrqLucene.java present, nothing compiled."""
    monkeypatch.setattr(paths, "REPO_ROOT", tmp_path)
    tools = tmp_path / "tools" / "lucene"
    lib = tools / "lib"
    lib.mkdir(parents=True)
    for name in lucene_index.JARS:
        (lib / f"{name}-{lucene_index.LUCENE}.jar").write_bytes(b"")
    (tools / "OrqLucene.java").write_text("class OrqLucene {}\n", encoding="utf-8")
    return tools


@pytest.mark.parametrize("present, why", [
    ((), "falta java y javac (JDK 21)"),
    (("java",), "falta javac (JDK 21)"),
    (("javac",), "falta java (JDK 21)"),
])
def test_java_ready_names_what_is_missing(monkeypatch, present, why):
    _fake_path(monkeypatch, *present)
    assert lucene_index.java_ready() == (False, why)


def test_java_ready_with_jdk(monkeypatch):
    _fake_path(monkeypatch, "java", "javac")
    assert lucene_index.java_ready() == (True, "JDK listo")


def test_java_ready_accepts_a_jdk_newer_than_21(monkeypatch):
    # _classpath compiles with --release 21, so JDK 22+ works; a future version check must not reject it.
    _fake_path(monkeypatch, "java", "javac")
    monkeypatch.setattr(lucene_index.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(
        argv, 0, stdout="javac 25.0.3\n", stderr='openjdk version "25.0.3" 2026-04-21 LTS\n'))
    ok, _ = lucene_index.java_ready()
    assert ok is True


def test_prepare_without_jdk_raises_before_compiling(monkeypatch):
    _fake_path(monkeypatch)
    monkeypatch.setattr(lucene_index, "_classpath", lambda: pytest.fail("_classpath must not run without a JDK"))
    with pytest.raises(OrqError, match="Sin JDK el índice Lucene no arranca"):
        lucene_index.prepare()


def test_classpath_without_javac_raises(monkeypatch, lucene_tools):
    _fake_path(monkeypatch, "java")
    with pytest.raises(OrqError, match=r"hace falta un JDK \(javac\)"):
        lucene_index._classpath()


def test_classpath_compiles_with_release_21(monkeypatch, lucene_tools):
    _fake_path(monkeypatch, "java", "javac")
    seen = []

    def fake_run(argv, **kw):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(lucene_index.subprocess, "run", fake_run)
    cp = lucene_index._classpath()
    argv = seen[0]
    assert argv[0].endswith("javac.exe") and argv[argv.index("--release") + 1] == "21"
    assert str(lucene_tools / "classes") in cp.split(lucene_index.os.pathsep)


def test_classpath_reports_compiler_error_from_old_jdk(monkeypatch, lucene_tools):
    # Today a JDK older than 21 passes java_ready and only fails here, at compile time.
    _fake_path(monkeypatch, "java", "javac")
    monkeypatch.setattr(lucene_index.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(
        argv, 2, stdout="", stderr="error: release version 21 not supported\n"))
    with pytest.raises(OrqError, match="no compiló OrqLucene: error: release version 21 not supported"):
        lucene_index._classpath()


def test_java_without_java_raises(monkeypatch):
    _fake_path(monkeypatch, "javac")
    monkeypatch.setattr(lucene_index, "_classpath", lambda: pytest.fail("_classpath must not run without java"))
    with pytest.raises(OrqError, match="hace falta Java"):
        lucene_index._java("search", "idx", "query.txt", "5")
