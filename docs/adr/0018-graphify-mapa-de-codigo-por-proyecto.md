# 0018. Graphify indexa el mapa de código por proyecto

- Estado: aceptado
- Fecha: 2026-12-14
- Origen: manual
- Enmienda a: 0002, 0010, 0011, 0017

## Contexto

Lucene (ADR 0017) indexa solo specs y fuente de verdad escrita. El explorador redescubre el código leyendo el worktree en cada tarea. Graphify construye un grafo determinista (AST, sin LLM para código) de calls e imports. Obsidian es solo un visor humano opcional del export; no entra al runtime.

## Decisión

- El perfil declara `[code_graph]` (`enabled`, `exclude_tests`, `ignore`). Se configura en `orq init`.
- El orquestador instala Graphify bajo `<ORQ_HOME>/tools/graphify` (venv propio), no como dependencia obligatoria del paquete ni MCP personal del usuario (ADR 0010).
- El grafo vive en `<ORQ_HOME>/code-graph/<proyecto>/`, nunca dentro del proyecto orquestado (ADR 0011). Se construye sobre `profile.root`, no sobre cada worktree.
- En `prepare`/`explore`, si está habilitado, se sincroniza el grafo y se pegan al prompt del explorador trozos terse (`query` acotada + hubs). No se expone Obsidian ni el HTML a los agentes.
- Lucene sigue siendo el índice de documentos. Graphify no indexa specs ni sustituye `orq graph` (Mermaid de LangGraph).

## Consecuencias

- `orq init` pregunta e instala el mapa; `orq map` lo reconstruye o consulta.
- Sin red en el primer install de Graphify, el init puede dejar `enabled` y fallar el extract: se reintenta en `orq map` o en la siguiente tarea.
- El ignore de extracción se aplica solo durante el extract (archivo temporal en la raíz); no deja artefactos permanentes en el proyecto.
