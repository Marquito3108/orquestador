# 0028. Reabrir reinicia la huella y el tiempo, y el PO no cierra registros

- Estado: aceptado
- Fecha: 2026-12-17
- Origen: manual
- Enmienda a: 0021, 0024, 0025, 0026

## Contexto

Dos líneas de trabajo se integraron a la vez. Una trajo la trazabilidad de specs (0019), los relevos y el corte por
estancamiento (0021) y el tope de tiempo por tarea (0024). La otra trajo el PO que revisa el backlog (0025), la
reapertura de una tarea `deferred` (0026) y las derivadas que solo nacen si se pueden ejecutar (0027). Cada una era
correcta por separado. Juntas chocaban en tres puntos:

- **Reapertura y estancamiento**: `orq run` reabría la tarea con los reintentos en cero, pero conservaba la huella del
  último fallo. Si el primer fallo tras reabrir era el mismo que la dejó `deferred`, el corte por estancamiento la
  devolvía a `deferred` sin un solo reintento real.
- **Reapertura y tope por tarea**: el tiempo activo seguía sumando desde el inicio. Una tarea que quedó `deferred` por
  agotar `gates.max_task_minutes` volvía a `deferred` en el primer fallo. Lo mismo pasaba en `supervised` cuando una
  persona aprobaba reintentar en el GATE-HUMAN.
- **PO y registros**: los huecos de trazabilidad, lo fuera de alcance y lo bloqueado entran al backlog como `question`.
  El PO podía cerrarlos como `resuelta` porque el id aparece en la spec, justo lo que los hace necesarios. Una omisión
  desaparecía sin que nadie la viera.

Además, `defer` reemplazaba el motivo («el mismo fallo se repitió», «se agotó el tiempo») por un texto genérico, y quien
reabría la tarea no sabía por qué se había atascado.

## Decisión

- Reabrir una tarea `deferred` y aprobar un reintento en el GATE-HUMAN son decisiones humanas. Las dos:
  - reinician la huella del fallo y vuelven a abrir todas las zonas;
  - guardan en `active_from` el tiempo activo de ese momento. El tope por tarea cuenta desde ahí. `active_s` conserva
    el total y `orq task status` lo sigue mostrando.
- `defer` conserva el motivo en el detalle: `enviada al backlog tras N intentos: <motivo>`.
- Al reabrir, el implementador recibe ese motivo. Si la tarea se atascó repitiendo el mismo fallo, se le pide otro
  enfoque: buscar la causa en el código que produce el error, y si la causa está fuera de su zona, decirlo en `blocked`.
- Los títulos que empiezan por `Hueco de trazabilidad: `, `Fuera de alcance: ` o `Bloqueado: ` son registros, no
  dudas de producto. Siguen pasando por el PO, como toda nota (0025), pero el PO no los cierra y no les cambia el
  título ni el detalle. Los prefijos viven en `po.py` y el grafo arma los títulos con ellos.
- Los ADR de la segunda línea se renumeraron a 0025, 0026 y 0027 para no repetir los números 0019 a 0021.

## Consecuencias

- Reabrir da a la tarea una vuelta completa: reintentos, zonas y tiempo.
- Un tope por tarea limita cada tramo entre decisiones humanas, no la vida entera de la tarea. Quien quiera cortar una
  tarea para siempre la aborta.
- Las omisiones de la spec quedan en el backlog hasta que una persona las cierre.
- El PO sigue gastando una llamada por cada registro, aunque no pueda cerrarlo. Se puede ahorrar con otra decisión.
