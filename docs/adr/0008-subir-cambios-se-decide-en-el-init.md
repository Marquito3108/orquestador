# 0008. Subir cambios se decide en el init y solo ramas orq/*

- Estado: aceptado
- Fecha: 2026-12-07
- Origen: manual

## Contexto

Para que `full` cierre el ciclo, el orquestador debe poder publicar su trabajo. Publicar es una acción visible para el
equipo, así que no puede activarse por omisión ni depender de lo que decida un agente.

## Decisión

- El init pregunta explícitamente si el orquestador puede subir cambios, a qué remote y en qué modos (`supervised`,
  `full` o ambos). Por omisión no sube.
- Solo el orquestador ejecuta git; los agentes tienen git denegado.
- Solo se publica la rama de la tarea `orq/<tarea>`, nunca la rama base. Se verifica que el remote exista en cada repo.
- Se sube solo si: `git = push_branch`, el modo de la tarea está en `push_modes`, hay remote y el aislamiento no es
  `in_place` (no existe rama propia que publicar). El perfil rechaza `in_place` con `push_branch`.
- En `supervised` el gate de cierre muestra si al aprobar se va a subir.

## Consecuencias

- Fusionar a la rama base sigue siendo una decisión humana (PR o merge manual).
- Un push fallido marca la tarea como fallida y, en `full`, va al backlog como crítico.
