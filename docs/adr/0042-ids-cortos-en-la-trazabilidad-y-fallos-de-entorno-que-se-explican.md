# 0042. Ids cortos en la trazabilidad y fallos de entorno que se explican

- Estado: aceptado
- Fecha: 2026-12-28
- Origen: manual
- Enmienda a: 0019, 0040, 0041

## Contexto

Al revisar las últimas tareas de un proyecto con spec propia (monolito Java y Angular) que no llegaron a `done`:

- El planificador copió el criterio completo en el `id` de `traces` (`QC-1 RPC … sin token`). El check
  `ids del plan citados en pruebas` buscaba esa frase entera en las pruebas, que citan `QC-1`. Con el build y las
  pruebas en verde, la tarea fallaba siempre igual, el corte por huella repetida (ADR 0021) la mandaba a `deferred` y
  ningún agente podía corregirlo.
- Cuando `npm test` fallaba sin un archivo identificable, el diagnóstico pausaba con un mensaje genérico y sin la salida del
  comando: quien reanudaba no sabía qué había pasado.
- El preflight de captura se detenía a la primera vez que el servidor no servía la prueba de pertenencia, aunque suele
  ser un arranque lento, y el mensaje no decía qué debía hacer el comando.
- Un plan que pide e2e o capturas en un proyecto sin comando `e2e` o `capture` solo se enteraba al cerrar, con todos esos ids
  sin verificar.

## Decisión

- **Ids cortos.** `trace.split_id` separa el token (`QC-1`) del texto que lo acompaña. `normalize_plan` deja el token en
  `id` y mueve el texto a `detail`; el prompt del planificador pide solo el id corto. `cited_in_tests` busca el token, de
  modo que los planes ya guardados con ids largos también se comprueban.
- **Diagnóstico con cola.** Cuando no se identifica ningún fallo, el diagnóstico (y el de runner desconocido) incluye las
  últimas 40 líneas con contenido de la salida (`tail`), que llegan al evento y a la pausa.
- **Preflight con reintentos.** Si el servidor no sirve la prueba de pertenencia, el preflight reintenta hasta 3 veces con
  espera creciente y limpia la salida entre intentos. El error final dice cuántos intentos hubo y qué debe hacer el
  comando `capture` (servir `ORQ_PORT` y dejar `ORQ_CAPTURE_READY`). Las demás fallas del preflight no se reintentan.
- **Avisar al planificar.** El gate del plan advierte (`verificación: …`) y deja el evento `plan_warning` cuando el plan
  cubre ids con `e2e` y ningún componente tiene comando `e2e`, o toca pantallas sin comando `capture`. En `full` el
  aviso queda en el detalle de la aprobación.

## Consecuencias

- Un id largo en un plan ya no manda una tarea sana a `deferred`.
- Una pausa por pruebas sin fallo identificable se puede diagnosticar sin abrir los logs.
- Un arranque lento del servidor de captura deja de cancelar tareas; un servidor que nunca sirve falla con una explicación.
- La falta de e2e o captura se ve antes de gastar vueltas de agentes, aunque el cierre sigue sin fusionar solo con
  evidencia pendiente (ADR 0041).
- Un token de id que no tenga forma `PREFIJO-…` con algún dígito se conserva entero: el cambio no altera ids que ya eran
  cortos.
