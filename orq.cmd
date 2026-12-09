@echo off
rem Lanzador del orquestador: usa el venv de este repo (orq.exe de .venv\Scripts lo bloquea la politica del equipo).
set PYTHONUNBUFFERED=1
"%~dp0.venv\Scripts\python.exe" -m orquestador %*
