# 0011. Aislamiento del espacio de trabajo y artefactos generados

- Estado: aceptado
- Fecha: 2026-12-07
- Origen: manual y prueba real

## Contexto

Los proyectos pueden ser un solo repo, varios repos (uno por microservicio o microfront) o una carpeta sin git. Además,
en la prueba real el implementador corrió las pruebas y los `__pycache__/*.pyc` entraron al diff y casi al commit.

## Decisión

- El init elige el aislamiento:
  - `worktree`: un worktree del repo raíz en la rama `orq/<tarea>`.
  - `multi_repo`: un worktree por componente que es su propio repo, solo de los que toca el plan. Un plan con archivos
    fuera de esos repos falla en lugar de adivinar.
  - `in_place`: directo en la carpeta (sin rama propia, sin commit ni push).
- Los worktrees viven en `<ORQ_HOME>/wt/<proyecto>/<tarea>`, nunca dentro del proyecto.
- El perfil tiene `workspace.ignore` (por omisión: cachés de Python, `node_modules`, `.gradle`, etc.). Esos archivos
  nunca cuentan como cambios de la tarea.
- El commit incluye exactamente los archivos revisados, no `git add -A`: lo que dejen las pruebas o los builds después de
  la revisión no entra.

## Consecuencias

- Un artefacto nuevo de algún stack se agrega a `workspace.ignore` en el perfil, sin tocar código.
- Lo que el revisor aprobó es lo que se commitea y se sube.
