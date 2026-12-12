class ServiceError(Exception):
    """A user-facing failure. ``message`` is Polish and safe to display."""

    def __init__(self, message: str, status: int = 400, code: str = "invalid") -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


class NotFound(ServiceError):
    def __init__(self, message: str = "Nie znaleziono.") -> None:
        super().__init__(message, 404, "not_found")


class Conflict(ServiceError):
    def __init__(self, message: str) -> None:
        super().__init__(message, 409, "conflict")
