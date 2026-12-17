# 0024. Tiempo por agente y por tarea

- Estado: aceptado
- Fecha: 2026-12-16
- Origen: manual
- Enmienda a: 0015, 0021

## Contexto

Cada agente tenía el mismo tope (1200 s por omisión). Si se pasaba, la tarea quedaba `failed` aunque hubiera escrito
casi todo, y había que relanzarla a mano (ADR 0015). Además, cada reintento volvía a correr a todos los escritores
(código, pruebas, e2e, infraestructura) aunque el fallo fuera de una sola zona. Una feature que necesitaba varios
intentos multiplicaba el tiempo por agentes × vueltas, sin un límite para la tarea completa.

## Decisión

- **Tope por rol**: `models.timeouts` permite un tope propio por rol (p. ej. `implementer = 2400`, `reviewer = 600`).
  Los roles sin entrada usan `models.timeout_s`. El `init` pregunta el tope general.
- **Continuar en vez de fallar**: si un agente se corta por tiempo, se le llama de nuevo hasta `models.timeout_retries`
  veces (1 por omisión) en el mismo paso. Si escribe código o pruebas, se le avisa que lo que ya escribió sigue en los
  archivos y que continúe desde ahí; si solo lee, que vaya a lo esencial. Si vuelve a cortarse, la tarea queda `failed`
  como antes y `orq run` reintenta el paso (ADR 0015).
- **Reintentar solo lo implicado**: cada vuelta de corrección guarda `retry_roles`.
  - Si falla el check de citas, se rehacen las pruebas.
  - Si falla un comando y su salida nombra archivos cambiados, se rehacen las zonas de esos archivos más el código,
    porque una prueba que falla puede ser culpa del código.
  - Si el revisor señala archivos o ids, se rehacen sus zonas.
  - Si no se puede atribuir, se rehace todo.
  - Las zonas que no se repiten conservan su relevo de la vuelta anterior. Una decisión humana vuelve a abrir todas.
- **Tope por tarea**: el orquestador suma el tiempo activo de la tarea (agentes y comandos) en `orq.db`. Con
  `gates.max_task_minutes` mayor que 0, al superarlo deja de reintentar: `full` pasa a `defer` y `supervised` al
  GATE-HUMAN, con el motivo. Por omisión no hay tope. Una pausa en un gate no cuenta.
- **Visible**: cada aviso de un escritor o del revisor dice la vuelta (`vuelta 2/3`) y su tope, `corrige solo: …` dice
  qué zonas se repiten, y `orq task status` muestra el tiempo activo.

## Consecuencias

- Una feature grande ya no pierde el trabajo de un agente por un corte de tiempo, y una corrección de pruebas no
  vuelve a correr el código, el e2e ni la infraestructura.
- La atribución es por rutas que aparecen en la salida: si un comando no nombra archivos, se paga una vuelta completa.
