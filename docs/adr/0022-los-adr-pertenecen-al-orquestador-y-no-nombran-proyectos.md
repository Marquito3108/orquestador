# 0022. Los ADR pertenecen al orquestador y no nombran proyectos concretos

- Estado: aceptado
- Fecha: 2026-12-16
- Origen: manual
- Sustituye a: 0004

## Contexto

El orquestador sirve a cualquier proyecto. Si sus propios documentos nombran un proyecto, un producto o un cliente
concreto, un agente o una persona puede tomar ese caso como regla general y traer al trabajo supuestos de un proyecto
que no es el que está atendiendo.

El ADR 0004 tenía una decisión vigente, pero su contexto nombraba un proyecto concreto. Por su propia regla («un ADR no
se reescribe»), marcarlo como sustituido no basta: el texto seguiría ahí.

Además, mezclar los ADR del orquestador con los de los proyectos que orquesta lleva a que los agentes tomen como
vigentes decisiones de otro repositorio.

## Decisión

- Hay dos almacenes de ADR, los dos propiedad del orquestador:
  - `docs/adr/` de este repo: decisiones de diseño del orquestador.
  - `<ORQ_HOME>/adr/<proyecto>/`: decisiones que el orquestador toma al trabajar en un proyecto.
- El orquestador nunca escribe ADR dentro de un proyecto. Tampoco usa como contexto los ADR que encuentre en él.
- Los agentes solo reciben el índice de los ADR del orquestador para ese proyecto, y la instrucción explícita de no
  tomar como vigentes los documentos de decisión del repositorio.
- Un ADR no se reescribe: solo cambia su estado. Reemplazar una decisión es un ADR nuevo que declara a cuál sustituye.
- **Los ADR de `docs/adr/` no nombran proyectos, productos ni clientes concretos.** Los ejemplos se escriben en
  genérico («un proyecto con backend», «un repo con sus propios ADR»).
- **Única excepción a «no se reescribe»**: si un ADR de `docs/adr/` nombra un proyecto concreto, se sustituye por uno
  nuevo y su texto se reduce a una ficha. La ficha conserva el número, el título, `Estado: sustituido` y
  `Sustituido por`, y dice que el texto se retiró. Así no se rompen las referencias por número.

## Consecuencias

- El ADR 0004 queda como ficha sustituida. Donde otro ADR cita al 0004 (por ejemplo, la enmienda del 0017), se lee como
  este ADR: las reglas son las mismas.
- Los repos de los proyectos no se ensucian con archivos del orquestador.
- Si un proyecto tiene sus propios ADR y deben respetarse, hay que listarlos como archivo de convenciones en el `init`.
  Es una decisión explícita del usuario.
- El texto retirado sigue en el historial de git. Este ADR evita que se lea como documento vigente, pero no reescribe
  la historia.
