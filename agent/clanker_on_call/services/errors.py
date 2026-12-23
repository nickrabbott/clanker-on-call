class ServiceError(Exception):
    code = "service_error"

    def __init__(self, message: str, *, details: dict | None = None):
        super().__init__(message)
        self.details = details or {}


class ServiceTimeoutError(ServiceError):
    code = "service_timeout_error"


class ServiceAuthenticationError(ServiceError):
    code = "service_auth_error"


class ServiceConnectionError(ServiceError):
    code = "service_connection_error"
