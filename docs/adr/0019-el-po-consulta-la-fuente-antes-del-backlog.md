# 0019. El PO consulta la fuente antes de dejar abierto el backlog

- Estado: aceptado
- Fecha: 2026-12-16
- Origen: manual
- Enmienda a: 0005, 0013, 0017

## Contexto

Preguntas, followups y avisos de UX o ADR entraban al backlog abierto aunque la solicitud o la spec declarada ya los cubrieran. El índice Lucene (ADR 0017) ya pega trozos a los agentes durante la tarea, pero nadie lo usaba para decidir si esa nota hacía falta.

## Decisión

- Hay un agente `po` (Sonnet, solo lectura). No escribe código y no elige la siguiente arista del grafo.
- Toda nota pasa por él antes de quedar abierta. Consulta la solicitud de la tarea y el índice de la fuente de verdad (specs y requerimientos declarados). Si no hay índice, decide con la solicitud.
- Veredictos: `vigente` (queda abierta), `resuelta` (la fuente o la solicitud ya responde) y `sin_respaldo` (ni la solicitud ni lo declarado lo piden). Los dos últimos cierran la nota con el motivo; no aparecen en el backlog abierto.
- Un crítico, un aplazamiento, un fallo o un motivo que el chat ya dio queda abierto aunque el PO opine lo contrario. Si el PO no responde, la nota se anota igual.
- Las tareas derivadas de `full` no pasan por él: no van al backlog.

## Consecuencias

- Cada nota de producto cuesta una llamada. El recorrido implement → checks → review no espera un veredicto para elegir su arista.
- `orq backlog list` sigue mostrando solo lo abierto. La nota cerrada queda en la base, con la resolución del PO.
