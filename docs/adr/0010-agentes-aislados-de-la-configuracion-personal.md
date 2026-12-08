# 0010. Los agentes corren aislados de la configuración personal de Claude

- Estado: aceptado
- Fecha: 2026-12-07
- Origen: prueba real con Claude 2.1.332

## Contexto

En la primera prueba real el planificador no pudo leer ningún archivo y el plan costó 0.53 USD:

- Cargaba la configuración personal del usuario (hooks, MCP, skills, CLAUDE.md global): unos 122 000 tokens de
  contexto, y un hook personal le pedía la clave de Jira antes de usar herramientas.
- La raíz del proyecto llegó como ruta corta de Windows (`MARCO~1.MAR`), que no coincidía con las reglas de permisos,
  y Claude negó Read y Glob.

## Decisión

- Toda llamada a Claude lleva `--setting-sources project --strict-mcp-config --disable-slash-commands` además de
  `--permission-mode dontAsk` y las herramientas explícitas del rol (ADR 0003). Solo aplica la configuración del
  proyecto, no la del usuario.
- La raíz del perfil y el directorio de trabajo del agente se normalizan a ruta absoluta larga.

## Consecuencias

- Con el aislamiento la misma tarea costó 0.04 USD, con cero herramientas denegadas.
- Las reglas personales del usuario no aplican dentro del orquestador; lo que deba aplicar se declara en el perfil
  (convenciones, permisos) o en la configuración del propio proyecto.
