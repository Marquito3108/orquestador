# 0019. Trazabilidad de specs y evidencia de cierre

- Estado: aceptado
- Fecha: 2026-12-16
- Origen: manual (evaluación de QA de entregas hechas con el orquestador)
- Enmienda a: 0005, 0013

## Contexto

Al evaluar entregas hechas con el orquestador aparecen tres fallas que no dependen del stack ni del proyecto:

- **Fidelidad**: faltan operaciones, campos o reglas que la spec pide. El plan no estaba obligado a decir qué partes de
  la spec cubría, así que lo omitido no se veía.
- **Cobertura**: hay pruebas que citan un criterio que no comprueban, y criterios sin prueba.
- **Autorreporte**: el cierre se basaba en lo que el agente decía, no en lo que se había comprobado.

Cada proyecto nombra sus specs a su manera (REQ-12, US-4, AC-3, SR-7, 4.2.1…) o no las numera. El orquestador no puede
traer una convención fija.

## Decisión

- El perfil declara `[trace]`: `prefixes` (los del proyecto), `test_prefixes` (cuáles son criterios de aceptación y
  exigen prueba) y, como alternativa avanzada, `id_pattern` (una expresión regular propia). **Por omisión no hay
  prefijos y no se traza nada.** El `init` lee el corpus declarado y propone los prefijos que aparecen varias veces con
  números distintos. Descarta siglas conocidas (UTF, ISO, CVE…) y deja que la persona los confirme. Las claves de Jira
  del proyecto nunca cuentan como ids de spec.
- El plan lleva `traces`: cada id con `how` = `code`, `test`, `e2e` u `out_of_scope` (con motivo en `detail`).
- En el nodo `plan`, el orquestador extrae los ids del requerimiento y calcula los **huecos**: ids sin traza, criterios
  sin prueba y trazas de prueba sin archivos de prueba en `files`. Si hay huecos, el planificador rehace el plan **una
  vez** con esa lista. Lo que quede va a `trace_gaps`: advertencia en el GATE-PLAN (`supervised`) o pregunta en el
  backlog (`full`, que no se detiene). Lo `out_of_scope` también va al backlog en `full`.
- En `checks`, el orquestador agrega un check propio (`trace`): cada id con `test`/`e2e` debe estar citado en un
  archivo de prueba (los cambiados por la tarea o los que ya existían). Si falta, cuenta como un comando fallido.
- El revisor da un veredicto por id (`verified`, `partial`, `missing`). Como revisa por partes, se queda el mejor
  veredicto. Un `missing` en alcance es un hallazgo `major`.
- Al cerrar (`done` o `deferred`) se escribe la evidencia en `<ORQ_HOME>/evidence/<proyecto>/<tarea>.md|json`: [V] lo
  que comprobó el orquestador y [S] lo que juzgó un agente. «Hecho = sí» exige comandos en verde, la prueba citada si
  el id la pide y el veredicto `verified`. `orq task report <tarea>` la muestra.

## Consecuencias

- Un proyecto sin prefijos, o un requerimiento sin ids, funciona como antes. La evidencia se escribe igual, con los
  comandos.
- Citar un id no basta para el revisor: tiene que ver la condición afirmada. El check `trace` solo garantiza la cita.
- Un plan dado desde el chat no se rehace solo: sus huecos se muestran o van al backlog.
