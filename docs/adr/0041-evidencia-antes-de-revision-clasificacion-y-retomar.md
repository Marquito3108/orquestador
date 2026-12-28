# 0041. Evidencia antes de revisión, clasificación de hallazgos y retomar sin reiniciar

- Estado: aceptado
- Fecha: 2026-12-27
- Origen: manual
- Enmienda a: 0021, 0034, 0040

## Contexto

En el flujo anterior (ADR 0040):

- `capture` corría después de `review` y `security`. El revisor juzgaba el diff sin ver si las capturas o las E2E se
  habían ejecutado, y a veces rechazaba cambios reales por no poder comprobar algo en ejecución.
- Todos los hallazgos graves del revisor abrían una vuelta de escritores por igual, aunque la causa fuera falta de
  evidencia de entorno o una decisión de producto pendiente. Eso gastaba reintentos, ensuciaba las lecciones del proyecto
  y terminaba dejando la tarea en `deferred` sin defecto de código.
- `preflight` corría antes de planificar sobre cualquier tarea de un proyecto con `[design]`, deteniendo también tareas
  puramente de backend o proyectos sin `capture` configurado.
- El diagnóstico aislado de pruebas pausaba ante runners no reconocidos y no reconocía la salida de pruebas unitarias
  de Angular (`FAIL  |<proyecto>| <spec> > ...`) ni su comando aislado (`ng test --watch=false --include <spec> --filter ...`).
- En cada vuelta el revisor volvía a recibir todo el diff y, al reabrir una tarea `deferred`, se volvía a llamar a los
  escritores desde `isolate` aunque el fallo hubiera sido en `checks` o por falta de captura.

## Decisión

- **A. Evidencia antes del revisor.**
  - El orden de verificación tras escribir queda: `checks` (incluye `e2e` si está declarado) → `capture` → `review` →
    `security` → `visual` → `gate_close`.
  - El revisor recibe el resumen de E2E y de `capture` que el orquestador sí corrió y no rechaza por lo que no se pudo
    ejecutar.
  - La captura sigue ligada al diff: si una corrección cambia el diff, `checks` y `capture` se repiten.
  - `preflight` corre después de aprobar el plan y solo cuando la tarea toca pantallas (`plan.screens`) y hay un comando
    `capture` configurado. Una tarea sin pantallas (por ejemplo, solo backend) nunca se detiene por `preflight`.

- **B. Clasificar el fallo antes de gastar una vuelta.**
  - Cada hallazgo del revisor declara su causa (`cause`): `code`, `test`, `evidence` o `decision`.
  - El orquestador contrasta esa etiqueta contra los comandos y capturas que realmente corrieron: conserva como `code` o
    `test` los defectos concretos de código, plantillas, navegación, permisos o pruebas (`test.skip`, criterios sin
    afirmar), y reclasifica como `evidence` lo que solo expresa falta de ejecución real.
  - `code` y `test` abren vuelta normal de corrección y guardan lecciones si hay rechazo.
  - `evidence` no llama escritores, no suma reintentos ni deja la tarea en `deferred`. Si falló un comando por entorno
    (`setup`, `capture`, `e2e` con `ECONNREFUSED`, etc.), la tarea pausa reanudable con `orq run`. Si el comando no está
    configurado, llega al `GATE-CIERRE` con la lista de pendientes y nunca se fusiona sola.
  - `decision` registra la pregunta en el backlog y queda como pendiente visible en el cierre, sin llamar escritores.
  - Si se mezclan causas en una misma revisión, solo `code` y `test` van a los escritores; el resto queda como pendiente.
  - En trazabilidad (`missing_findings`), un `missing` debido a falta de ejecución no se vuelve hallazgo `major` de código;
    un `missing` por falta de implementación sí.
  - En `test_diagnosis`, un runner desconocido devuelve estado `unknown` y sigue la vuelta normal sin pausar. Angular se
    reconoce limpiando el prefijo `|<proyecto>|` y se aísla con `ng test --watch=false --include <spec> --filter <nombre>`.

- **C. Retomar, no reiniciar.**
  - Se conservan `max_retries` y el corte por huella repetida (`failure_print`, ADR 0021).
  - Cada vuelta ejecuta solo las zonas señaladas (`retry_roles`) y conserva plan, relevo, ids verificados y hallazgos
    abiertos.
  - En vueltas siguientes, `review` recibe solo los archivos que cambiaron desde la revisión anterior más los hallazgos
    abiertos. Un id ya `verified` se conserva salvo que cambie alguno de sus archivos.
  - Al reabrir una `deferred` con `orq run`:
    - Si falló en `checks`, repite `checks` antes de llamar escritores (una prueba de reapertura que no quema un
      reintento si sigue fallando; si era intermitente, pasa sin gastar escritores).
    - Si faltaba evidencia o captura, retoma en `capture`.
    - Si falló en `review` o `security`, retoma solo en las zonas señaladas (`retry_roles`).

## Consecuencias

- Las tareas sin pantallas no dependen del entorno visual para planificar ni ejecutarse.
- Un fallo de entorno o una evidencia sin configurar deja de quemar reintentos de escritores y de contaminar `lessons`.
- «Hecho de verdad» (ADR 0034) suma `pending_evidence` y `pending_decisions`: con cualquiera de los dos abiertos, `full`
  no fusiona automáticamente y espera decisión en `GATE-CIERRE`.
- Las vueltas de corrección consumen menos contexto en `review` y reabrir una `deferred` aprovecha el avance que ya estaba
  en verde.
