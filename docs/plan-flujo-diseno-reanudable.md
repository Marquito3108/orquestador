# Plan: diseño verificable y reanudable

Base: `dev` (`ebba31a`). Objetivo: que la ausencia de evidencia no se confunda con una pantalla mal implementada.

1. **Preflight:** cargar el diseño fijado, verificar el comando en un checkout limpio de la base y capturar una pantalla conocida con un servidor de ese checkout. La ruta nueva se verifica al construirla. Un fallo detiene la tarea antes de llamar a los agentes.
2. **Contrato del plan:** acordar pantalla, ruta, estado y anchos; separar las pruebas de comportamiento de la medición del desbordamiento en Playwright (360 y 1440 px). La política del proyecto y el plan declaran el alcance de axe.
3. **Diagnóstico:** guardar el fallo de prueba y reproducirlo de forma aislada antes de asignar otra vuelta. Los fallos del entorno y de capturas se conservan como pasos reanudables, sin invocar escritores.
4. **Cierre:** exigir evidencia nueva de cada combinación pactada ligada al diff actual. Solo un hallazgo visual grave confirmado devuelve la pantalla al implementador. Bloquear la fusión automática con evidencia ausente, E2E saltada o diferencias pendientes.
5. **Reanudación:** conservar ID, worktree y rama. Si cambió el diff se repiten checks y revisiones; si solo se arregló la captura, se reintenta ese paso. Cancelar un worktree con cambios requiere un descarte explícito para retirarlo.

Verificación: pruebas con servidor ajeno, imagen incompleta, cambio de código mientras la tarea está pausada, diagnóstico no reproducible, diferencia visual grave frente a revisión inconclusa, E2E saltada y cancelación con archivos sin commit.
