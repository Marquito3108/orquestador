# 0016. Sin Lucene: la búsqueda sigue en SQLite

- Estado: sustituido
- Fecha: 2026-12-10
- Origen: manual
- Precisa a: 0001

## Contexto

Se evaluó indexar con Apache Lucene la fuente de verdad de los proyectos y sus specs o requerimientos. Los ports (PyLucene, Lucene.NET, C++, PHP, Ruby) son el mismo motor en otros runtimes: no indexan a la vez el código de varios lenguajes. PyLucene exige una JVM y un módulo nativo. El requerimiento de cada tarea, las convenciones (tope de 20 000 caracteres) y el resumen de ADR ya entran enteros al prompt. El código que una tarea va a tocar está en su worktree, no en un índice de la rama principal.

## Decisión

- Esta enmienda precisa el ADR 0001 y no lo sustituye. Siguen el grafo de LangGraph y los dos SQLite, sin servidor.
- No se agrega JVM ni Apache Lucene.
- El requerimiento, las convenciones y los ADR se siguen entregando en el prompt.
- Si hace falta buscar en el historial de requerimientos o de ADR, se usa FTS5 dentro de `orq.db`.
- No se indexa el código del proyecto. Cada tarea lee su worktree.

## Consecuencias

- El orquestador sigue siendo un proceso Python y dos archivos SQLite.
- Un índice de la rama principal no representa la revisión de la tarea.
- La búsqueda de vacantes (Q-201, `RegExp` sobre título y descripción) no entra en esta decisión.
