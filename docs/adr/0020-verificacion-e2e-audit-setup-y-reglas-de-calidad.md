# 0020. Verificación con e2e, audit y setup, y reglas de calidad para los agentes

- Estado: aceptado
- Fecha: 2026-12-16
- Origen: manual (evaluación de QA de entregas hechas con el orquestador)
- Enmienda a: 0002, 0013

## Contexto

Fallas de entrega que se repiten en cualquier tipo de proyecto:

- Pruebas de extremo a extremo que simulan la propia API, así que nunca prueban el sistema real.
- Dependencias vulnerables, errores internos ante entradas inválidas del cliente y validaciones flojas.
- Interfaces que se rompen en tamaños de pantalla soportados, controles sin nombre accesible o textos que mezclan
  idiomas.
- Pruebas que necesitan un servicio (BD, cola) sin declararlo, y suites que no terminan solas.

El orquestador solo corría build, test y lint, y no le decía nada a los agentes sobre esto.

## Decisión

- `Commands` suma `e2e`, `audit` y `setup`. Por componente se corre `setup` y luego `build`, `test`, `lint`, `e2e` y
  `audit`.
  - `setup` levanta lo que las pruebas necesitan. No es un check ni un comando del agente: si falla, la tarea queda
    `failed` y `orq run` reintenta el paso (ADR 0015).
  - `e2e` bloquea igual que `test`.
  - `audit` es **consultivo** por omisión (`quality.advisory_checks`): se muestra en el GATE-CIERRE y va al backlog en
    `full`, pero no provoca reintentos. Quitarlo de la lista lo vuelve bloqueante.
- `orq init` propone por ecosistema, sin imponer:
  - `e2e`: los scripts `e2e` o `test:e2e`, o la configuración de Playwright o Cypress.
  - `audit`: npm, pnpm y yarn; `pip-audit` si el proyecto lo declara; `composer audit`; `bundle-audit` si está en el
    Gemfile.
  - `setup`: lo ofrece si hay un archivo de docker compose, y por omisión no levanta nada.
- Si `test` o `e2e` se pasan de tiempo, el aviso dice que la suite no terminó sola.
- El perfil declara `[quality]` con valores **neutros** por omisión: `real_backend_e2e` (sí), `viewports` (vacío =
  los tamaños que soporte el producto), `ui_language` (vacío = el que ya usa el proyecto) y `advisory_checks` (audit).
  El `init` pregunta solo lo que aplica al tipo de proyecto: idioma y anchos si hay interfaz (con 360, 768 y 1440 como
  sugerencia solo para frameworks web), y backend real si hay backend.
- El system prompt de cada agente lleva «Calidad exigida» solo con lo que aplica a su rol y al proyecto:
  - Con backend: validar toda entrada; ante un error del cliente, responder el error de cliente de su protocolo y nunca
    un error interno; no relajar la seguridad existente.
  - Con interfaz: textos en el idioma del producto, nombre accesible en cada control, flujos que avanzan y avisan,
    recorrido en los tamaños soportados y revisión de accesibilidad automática de la plataforma.
  - Con backend y `real_backend_e2e`: las e2e no simulan la API propia y siembran los datos con todos los estados.
  - Una librería, una CLI o un proyecto de datos no reciben reglas de pantallas ni de protocolos.

## Consecuencias

- Un proyecto sin `e2e`, `audit` ni `setup` se comporta como antes.
- Las reglas son de comportamiento y salen del perfil: no nombran frameworks ni valores de un proyecto.
