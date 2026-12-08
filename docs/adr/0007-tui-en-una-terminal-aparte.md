# 0007. El TUI se abre solo en una terminal aparte

- Estado: aceptado
- Fecha: 2026-12-07
- Origen: manual

## Contexto

En `full` el orquestador trabaja sin detenerse y en `supervised` espera gates; en ambos casos la persona necesita ver
de un vistazo las tareas, los gates pendientes, el backlog y los últimos eventos sin teclear comandos.

## Decisión

- Cualquier comando del orquestador (salvo `tui` y `graph`) abre el TUI una sola vez en una ventana nueva:
  Windows Terminal (`wt -w new`) o, si no existe, una consola nueva; en macOS Terminal y en Linux el emulador disponible.
- Una sola instancia: `<ORQ_HOME>/tui.pid` y una verificación de que el proceso sigue vivo.
- El TUI es de solo lectura: abre `orq.db` con `mode=ro` y nunca escribe en el dominio.
- `ORQ_HOME` viaja como argumento (`tui --home`), porque la terminal nueva no hereda el entorno de quien la abre.
- No se redirige la salida del proceso lanzado y no se usa `rich.Live`: en Windows Terminal (ConPTY) ambas cosas dejan
  la ventana en negro. El panel se limpia y se reimprime cada 2 s, con una fila por registro y ajustado al alto de la
  terminal.
- Se puede desactivar: pregunta del init (`tui_autostart` en `<ORQ_HOME>/settings.toml`), `orq tui --autostart off`,
  `--no-tui` o `ORQ_NO_TUI=1`.

## Consecuencias

- La primera apertura en Windows puede tardar varios segundos (arranque de Python en una consola nueva).
- Sin terminal gráfica (CI, SSH) no se abre nada y el comando sigue normal.
