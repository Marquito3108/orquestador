# 0038. Un revisor de seguridad juzga el diff antes del cierre

- Estado: aceptado
- Fecha: 2026-12-24
- Origen: manual

## Contexto

El revisor juzga si el cambio cumple el requerimiento, el plan y las convenciones. La seguridad de lo que se construye
(autorización, secretos, inyección, datos sensibles, sesión, privilegios) no tenía un agente propio, y cargarla en el
revisor mezclaba dos juicios.

## Decisión

- Tras la revisión funcional, y solo si esa revisión aprueba, el rol **security** juzga el mismo diff. No tiene
  herramientas: el orquestador le da el diff, el plan y el resultado de los comandos, igual que al revisor.
- Usa el mismo esquema de hallazgos. Un `blocker` o un `major` rechaza el cambio y entra en el mismo ciclo de
  reintentos que la revisión. En `supervised`, agotados los reintentos, va a intervención humana; en `full`, al backlog.
- El modelo por omisión es `sonnet`. En el preset `opus` o `sonnet` sigue al revisor; en `personalizado` el init lo
  pregunta aparte.
- El GATE-CIERRE muestra el resumen de seguridad junto al de la revisión.

## Consecuencias

- Cada tarea que escribe código paga una llamada más, o una por parte si el diff se revisa en partes.
- Un hallazgo de seguridad no se cierra solo: vuelve al implementador o espera a una persona.
