# 0013. Agentes por zona, sobre los modos verify, supervised y full

- Estado: aceptado
- Fecha: 2026-12-08
- Origen: manual

## Contexto

Un solo agente que planea, escribe código, pruebas e infraestructura mezcla responsabilidades y no se puede verificar
qué tocó cada uno. El orquestador de SIGAD separa esos roles, pero sus modos (`analysis`, `experiment`) no son los de
este orquestador.

## Decisión

Los modos no cambian. Cambia quién hace cada tramo:

- **explorer** (Sonnet, solo lectura) localiza el contexto, una sola vez por tarea.
- **planner** (Opus) arma el plan a partir de ese contexto. Un plan dado desde el chat se salta a los dos.
- **ux** (Sonnet) juzga el plan solo si el proyecto tiene interfaz. `changes_needed` se muestra en el GATE-PLAN
  (`supervised`) y va al backlog (`full`); no es crítico y no detiene `full`.
- Tras el gate, escriben por zona según la ruta del plan: **implementer** (código), **tester** (pruebas), **e2e** y
  **devops** (Docker, CI, Terraform, k8s). Cada uno recibe solo sus archivos. Si cambia una ruta de otra zona, es una
  violación: en `full` es crítica y en `supervised` va a intervención humana.
- El orquestador corre build, test y lint. **reviewer** (Sonnet) juzga el diff. Si lo aprueba, **security** (Sonnet)
  revisa el mismo diff por riesgos de construcción (ADR 0028).
- `verify` recorre explorer, planner y ux, y termina: no escribe.

## Consecuencias

- Corregir un plan (`revise` / `edit`) reutiliza el contexto del explorador.
- Una zona ausente en el plan no llama a su agente.
