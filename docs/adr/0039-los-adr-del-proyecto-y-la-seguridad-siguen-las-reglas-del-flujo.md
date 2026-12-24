# 0039. Los ADR en los repos del proyecto y el revisor de seguridad siguen las reglas del flujo

- Estado: aceptado
- Fecha: 2026-12-24
- Origen: manual
- Enmienda a: 0021, 0022, 0024, 0038

## Contexto

Cuatro decisiones (ADR 0035 a 0038) llegaron de una línea de trabajo que no tenía los ADR 0019 a 0034. Al integrarlas
aparecieron choques que no salen como conflicto de texto:

- El ADR 0022 dice que el orquestador nunca escribe ADR dentro de un proyecto. El ADR 0036 decide lo contrario.
- El reintento del revisor de seguridad solo sumaba un intento. No cortaba si el mismo fallo se repetía, no miraba el
  tope de tiempo de la tarea y volvía a llamar a todas las zonas (ADR 0021 y 0024).
- El rol `security` no se podía usar en los topes de tiempo por rol del perfil.
- El esquema de revisión pide veredictos por id y lecciones, que son del revisor funcional.

## Decisión

- Del ADR 0022 deja de regir dónde viven los ADR de un proyecto: eso lo define el ADR 0036. Sigue vigente lo demás: los
  ADR de `docs/adr/` de este repo no nombran proyectos, productos ni clientes, y un ADR no se reescribe.
- Un rechazo de seguridad usa el mismo reintento que la revisión: rehace solo las zonas de los archivos señalados, corta
  si el mismo fallo se repite dos vueltas seguidas y respeta `gates.max_task_minutes`.
- `models.timeouts` acepta `security`.
- El revisor de seguridad no da veredictos por id ni deja lecciones. «Hecho = sí» (ADR 0019 y 0034) sigue dependiendo del
  revisor funcional. Seguridad es una condición anterior al cierre: sin su visto bueno la tarea no llega al GATE-CIERRE.
- Al reabrir una tarea `deferred`, el ADR que ya se escribió en su worktree se conserva y no se numera otro.

## Consecuencias

- Un hallazgo de seguridad que el implementador no logra corregir se detiene en la segunda vuelta igual, sin gastar el
  resto de los intentos.
- Los ADR que llegaron con los números 0025 a 0028 quedan como 0035 a 0038. Sus citas a otros ADR usan la numeración de
  este repo.
