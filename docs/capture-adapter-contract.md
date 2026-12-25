# Contrato del adaptador `capture`

Configura un componente de interfaz con `commands.capture`, un `design.preflight_screen` que ya funcione en el commit base y `design.capture_static_dir` (por omisión `public`). El servidor debe servir el contenido de ese directorio en `/`. El preflight corre el comando en un worktree temporal y limpio de la rama base, no en el checkout principal. `orq design --project <slug> --check` deja las imágenes de prueba en la ruta que imprime.

El adaptador del proyecto:

1. Levanta el servidor desde su directorio actual, en `127.0.0.1`, usando `ORQ_PORT`. No reutiliza un servidor existente. Abre el navegador con `ORQ_CAPTURE_ORIGIN` como origen. Cuando el servidor sirve el marcador `ORQ_CAPTURE_PROBE`, ORQ crea el archivo indicado en `ORQ_CAPTURE_READY`; espera ese archivo antes de continuar.
2. Lee `ORQ_CAPTURE_CASES`, una lista JSON de casos `{id, route, state, widths, axe}`. Con `ORQ_CAPTURE_PREFLIGHT=1`, recibe solo `id` y `widths`: el adaptador resuelve la ruta y el estado de esa pantalla conocida. En los demás casos abre la ruta y deja la interfaz en el estado pactado. `ORQ_SCREENS` y `ORQ_WIDTHS` se mantienen como listas de conveniencia, pero no representan los anchos específicos de cada pantalla.
3. Para cada caso/ancho, guarda en `ORQ_OUT` un PNG `<id>-<width>.png` con ancho real de `width` (en Playwright, usa un factor de escala de 1). Desde la misma sesión de captura lee el marcador del origen de la página y anota su contenido, además de la URL final observada. Escribe `orq-capture.json` con una fila `{id, width, url, state, probe}` por imagen. `state` indica el estado que el adaptador verificó en la interfaz (opcional en el preflight).
4. Cierra el navegador y detiene el servidor que levantó, tanto al terminar como al fallar. Un error debe devolver código distinto de cero.

ORQ verifica el marcador directamente por HTTP en un puerto nuevo y valida el recibo, las rutas y los PNG. Un script anterior que produce imágenes desde `localhost:4200` sin respetar el contrato queda pausado: no se aceptan sus imágenes aunque parezcan válidas.

El comando E2E es independiente de `capture`. Usa un reporter que muestre los resultados de la ejecución (por ejemplo, `--reporter=list` de Playwright). Una salida silenciosa, sin pruebas aprobadas o con pruebas saltadas no sirve como evidencia para una fusión automática.
