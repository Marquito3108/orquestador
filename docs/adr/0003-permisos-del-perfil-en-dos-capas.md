# 0003. Permisos declarados en el perfil y aplicados en dos capas

- Estado: aceptado
- Fecha: 2026-12-07
- Origen: manual

## Contexto

Cada proyecto necesita límites distintos: qué se puede leer, qué se puede escribir, qué comandos se pueden ejecutar, si
hay red y qué se hace con git. Confiar solo en el motor del agente no basta.

## Decisión

- `init` ofrece tres perfiles base (estricto, equilibrado, autónomo), editables campo por campo: rutas de escritura,
  protegidas y secretas, comandos permitidos (exactos o con argumentos), red, política de git y modos permitidos.
- Capa 1: el runner solo concede al agente las herramientas, rutas y comandos del perfil. El planificador solo lee y el
  revisor no tiene herramientas. Los comandos `git` y los destructivos están siempre denegados.
- Capa 2: después de cada implementación, el orquestador compara los archivos cambiados con el perfil. Si algo queda
  fuera, la tarea se escala: en `supervised` a una persona y en `full` como caso crítico.
- Git solo lo ejecuta el orquestador. Solo publica ramas `orq/*` y solo si `git = "push_branch"`.

## Consecuencias

- Aunque el agente o su motor fallen, un cambio fuera de los permisos nunca se cierra solo.
