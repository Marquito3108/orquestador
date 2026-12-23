# 0034. La fusión automática exige que la tarea esté hecha de verdad

- Estado: aceptado
- Fecha: 2026-12-21
- Origen: manual
- Enmienda a: 0019, 0031

## Contexto

Con `workspace.merge_on_close`, en `full` el orquestador aprobaba el cierre y fusionaba `orq/<tarea>` a la rama base si
el plan era de riesgo bajo (ADR 0031). El riesgo lo estima el planificador antes de escribir código. No dice nada de lo
que de verdad quedó hecho. Una tarea de riesgo bajo podía llegar a la base con un id de la spec sin cubrir, con un id
que el revisor dejó en `partial` o con trabajo que un agente reportó como bloqueado. Según el ADR 0019, eso no es
«hecho = sí».

Además, en `full` el chat resuelve los paros con `gate continue`, sin preguntar a nadie. Sobre un GATE-CIERRE, eso
aprobaba la fusión igual.

## Decisión

- En `full` con `merge_on_close`, la fusión es automática solo si el plan es de riesgo bajo y la tarea no tiene:
  - huecos de trazabilidad (`trace_gaps`);
  - ids en alcance sin veredicto `verified` del revisor (`partial`, `missing` o sin veredicto). Lo `out_of_scope` no
    cuenta;
  - nada en `blocked` de ningún escritor.
- Si falta algo, la tarea espera el GATE-CIERRE. El gate lleva en `reason` qué falta.
- `gate continue` no vale sobre un GATE-CIERRE: lo aprueba o lo rechaza una persona (`gate approve` o `gate reject`).
  La skill de chat lo muestra y decide solo con el ok explícito del usuario sobre ese gate.
- Sin `merge_on_close`, `full` cierra solo como antes: deja la rama local y no toca la base.

## Consecuencias

- Lo que llega solo a la rama base cumple lo mismo que pide la evidencia del ADR 0019.
- Un proyecto que no traza ids de spec no cambia: sin `traces` en el plan no hay ids que verificar.
- Más tareas de `full` se detienen en el cierre cuando el revisor no da veredicto por id. Es lo esperado: sin veredicto
  no hay «hecho».
