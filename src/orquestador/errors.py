class OrqError(Exception):
    """Error esperado del orquestador: se muestra al usuario sin traza."""


class ConfigError(OrqError):
    pass


class PermissionDenied(OrqError):
    pass


class AgentTimeout(OrqError):
    """Un agente superó su tope de tiempo. El grafo puede pedirle que continúe sobre lo que ya escribió (ADR 0024)."""
