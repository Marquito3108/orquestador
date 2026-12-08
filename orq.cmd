@echo off
rem Lanzador del orquestador: usa el venv de este repo (orq.exe de .venv\Scripts lo bloquea la politica del equipo).
"%~dp0.venv\Scripts\python.exe" -m orquestador %*
