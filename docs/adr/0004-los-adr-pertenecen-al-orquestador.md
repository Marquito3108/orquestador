# 0004. Los ADR pertenecen solo al orquestador

- Estado: sustituido
- Sustituido por: 0026
- Fecha: 2026-12-07
- Origen: manual

## Contexto

La versión anterior mezclaba sus ADR con los de los proyectos que orquestaba. Por ejemplo, los ADR del backend de Involve
se usaban como contexto de los agentes.

## Decisión

- Hay dos almacenes, los dos propiedad del orquestador:
  - `docs/adr/` de este repo: decisiones de diseño del orquestador.
  - `<ORQ_HOME>/adr/<proyecto>/`: decisiones que el orquestador toma al trabajar en un proyecto.
- El orquestador nunca escribe ADR dentro de un proyecto. Tampoco usa como contexto los ADR que encuentre en él.
- Los agentes solo reciben el índice de los ADR del orquestador para ese proyecto, y la instrucción explícita de no
  tomar como vigentes los documentos de decisión del repositorio.
- Un ADR no se reescribe: solo cambia su estado. Reemplazar una decisión es un ADR nuevo que declara a cuál sustituye.

## Consecuencias

- Los repos de los proyectos no se ensucian con archivos del orquestador.
- Si un proyecto tiene sus propios ADR y deben respetarse, hay que listarlos como archivo de convenciones en el `init`.
  Es una decisión explícita del usuario.
