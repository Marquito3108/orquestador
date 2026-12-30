# 0045. La e2e corre las specs de la tarea y su timeout es de entorno

- Estado: propuesto
- Fecha: 2026-12-29
- Origen: manual
- Enmienda a: 0043, 0044

## Contexto

Desde el ADR 0044 el tope `command_timeout_s` sí corta. En Involve, `npm run e2e` corre las 30 specs con un solo worker
y tarda unos 16 minutos: con el tope de 900 s falla siempre. La tarea 452 pasó siete veces por `checks` (17 min cada
una) y no llegó al revisor. El timeout se trataba como fallo de código: gastó tres vueltas y un GATE-HUMAN en algo que
ningún escritor puede arreglar. Además, la suite completa falla en specs ajenas a la tarea.

## Decisión

- Si el comando `e2e` de un componente lleva el marcador `{specs}`, el orquestador lo sustituye por las specs e2e que
  la tarea creó o cambió en ese componente (rutas relativas a su carpeta, entre comillas). Cuentan los archivos de
  `e2e/` con nombre de prueba (`.spec.`, `.test.`, `.e2e.`, `.cy.`) que existen; un helper no es una spec.
- Con `{specs}` y sin specs de la tarea, la e2e no se ejecuta y la pila no se levanta. En una tarea de pantalla eso
  queda como pendiente en el cierre («E2E: no se ejecutó»), igual que antes.
- Sin `{specs}` el comando corre tal cual, como hasta ahora.
- Un nombre de spec con caracteres que rompen el comando detiene los checks con un error claro.
- Un `e2e` que agota el tope (código -1) es un fallo de entorno: pausa reanudable con `orq run`, sin llamar escritores
  ni contar vuelta. El mensaje dice que la suite no cupo en el tope y cómo acotarla. El de `test` no cambia.

## Consecuencias

- El perfil decide: `e2e = "npx playwright test {specs}"` corre solo lo de la tarea; la suite completa queda fuera del
  gate (corrida aparte).
- Una regresión en una spec que la tarea no tocó ya no se detecta en el gate.
- Cambiar solo un helper de `e2e/` no dispara ninguna e2e.
- `tests/test_e2e_scoped.py` cubre la sustitución, el caso sin specs, el comando sin marcador, el nombre inseguro y la
  pausa por timeout.
