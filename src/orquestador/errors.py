class OrqError(Exception):
    """Error esperado del orquestador: se muestra al usuario sin traza."""


class ConfigError(OrqError):
    pass


class PermissionDenied(OrqError):
    pass
