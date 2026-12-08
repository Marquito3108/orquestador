# 0009. Jira por proyecto, configurado en el init

- Estado: aceptado
- Fecha: 2026-12-07
- Origen: manual

## Contexto

Buena parte del trabajo llega como tickets de Jira. El orquestador debe poder tomarlos y reportar el resultado, sin
volverse dependiente de Jira y sin guardar credenciales.

## Decisión

- El init pregunta si se conecta Jira y, si sí: sitio (`*.atlassian.net`), correo, nombre de la variable de entorno del
  token, proyectos, JQL de la bandeja, etiqueta para tickets automáticos, modo de esos tickets y permiso de escritura
  (`read`, `comment`, `comment_transition`).
- El token nunca se guarda: solo el nombre de la variable de entorno. Los errores lo enmascaran.
- `orq jira inbox` lista la bandeja; `orq jira take KEY --mode` crea la tarea con el ticket como requerimiento.
- `orq auto` toma solo los tickets con la etiqueta configurada y los corre en el modo configurado.
- Al terminar se comenta el ticket (y si se permite, se mueve a la transición de cierre). Un fallo de Jira nunca tumba la
  tarea: queda como decisión en el backlog.
- API REST v3 de Jira Cloud (`/rest/api/3/search/jql`), sin dependencias nuevas.

## Consecuencias

- Sin Jira configurado el orquestador funciona igual; Jira es una fuente de tareas más, no un requisito.
- Con `read` el orquestador nunca escribe en Jira.
