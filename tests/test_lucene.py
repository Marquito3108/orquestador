"""ADR 0017: Lucene indexa solo los documentos declarados y esos trozos llegan al agente."""
import pytest
from pydantic import ValidationError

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
    q = source_query("¿Qué roles usan CT-02b?", "INV-090 no está en la solicitud",
                     "H0-07 pide permiso real " + ("relleno " * 80) + " TOKEN-QUE-NO-DEBE-MANDAR")
    assert "CT-02b" in q and "INV-090" in q
    assert "TOKEN-QUE-NO-DEBE-MANDAR" not in q
    assert q.index("CT-02b") < q.index("roles")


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
