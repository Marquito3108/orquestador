# 0026. Los ADR del proyecto viven en los repos del proyecto

- Estado: aceptado
- Fecha: 2026-12-23
- Origen: manual
- Sustituye a: 0004
- Enmienda a: 0024

## Contexto

El ADR 0004 guardó las decisiones que el orquestador toma sobre un proyecto en `<ORQ_HOME>/adr/<proyecto>/`. Esa
carpeta no viaja con git: al clonar los repos de un proyecto y el orquestador en otra máquina, el orquestador arrancó
la serie en 0001 sin ver los ADR que ya existían. Además, desde el ADR 0024 el cierre aceptaba y commiteaba ADR dentro
del repo, así que había dos series: la de `ORQ_HOME`, que numeraba y aceptaba, y la del repo, que viajaba. En un
proyecto real seis ADR estaban aceptados en una y propuestos en la otra.

## Decisión

- Dos almacenes, cada uno en su git. Los ADR de diseño del orquestador siguen en `docs/adr/` de este repo. Los ADR que
  el orquestador toma sobre un proyecto viven en `docs/adr/` (`adr.dir` del perfil) de los repos de ese proyecto.
  `ORQ_HOME` no guarda ADR de proyecto.
- Una sola serie por proyecto. El siguiente número es el máximo visto en `docs/adr/` de todos los repos del perfil,
  leído de la rama base, más uno. El número se reserva en `orq.db` al crearlo, para que dos tareas concurrentes en
  worktrees distintos no lo repitan.
- Un archivo por decisión. Una decisión de un solo componente va a su repo. Una decisión que cruza componentes va al
  componente principal (`adr.primary`, que el init pregunta cuando hay más de un repo; por omisión el primero). El
  índice que reciben los agentes lista cada ADR con su repo.
- El ADR que el planificador marca en `plan.adr` se escribe en el worktree justo después del GATE-PLAN, en estado
  `propuesto`, y entra al diff: lo ve el revisor, cuenta en `changed` y el GATE-CIERRE lo acepta con el mecanismo del
  ADR 0024. No se escribe nada fuera del diff. No es violación de permisos aunque `write_paths` no cubra `docs/adr`.
- En `verify` no se escribe archivo: la propuesta va al backlog como `decision` con su texto. En `full` el archivo se
  escribe y el backlog recibe "Revisar ADR NNNN".
- Formato único al escribir: `- Estado: <propuesto|aceptado|rechazado|sustituido>` y, si aplica, `- Sustituye a: NNNN`.
  El parser acepta la línea con o sin guion, con negritas y con texto después, para leer los ADR escritos a mano.
- Los agentes reciben el índice y la instrucción de que los ADR vigentes son los de esas carpetas; cualquier otro
  documento de decisión del repo solo cuenta si está declarado en `conventions`. Los agentes no crean ni editan ADR.
- `orq init`, `orq show` y `orq adr list --project` imprimen la ruta de cada `docs/adr/`, el último número, el
  siguiente y cuántos ADR hay en la rama base que no están en el remoto.
- `orq adr migrate --project <slug>` copia una sola vez los ADR del almacén anterior al repo principal, sin renumerar y
  sin commit; lo que ya existe con otro estado se reporta para decidirlo a mano.

## Consecuencias

- Clonar los repos del proyecto trae sus ADR. Clonar solo el orquestador no, y `show` lo dice.
- Con `git = local_commit` un ADR existe en otra máquina solo cuando alguien hace push; el aviso lo muestra, no lo
  impide (ADR 0008 sigue vigente).
- El perfil del proyecto sigue en `ORQ_HOME` (ADR 0002): en una máquina nueva hay que repetir el `init` o copiarlo.
- `AdrStore.for_project` y `paths.project_adr_dir` desaparecen; queda `paths.legacy_project_adr_dir` solo para la
  migración.
