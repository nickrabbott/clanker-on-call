"""Shared HTTP response lifetime and transport error translation."""

import json
import socket
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http import HTTPStatus
from http.client import HTTPException, HTTPResponse
from urllib.error import HTTPError, URLError

from .errors import (
    ServiceAuthenticationError,
    ServiceConnectionError,
    ServiceError,
    ServiceTimeoutError,
)


def translate_transport_error(reason: object, service_name: str) -> ServiceError:
    """Map a socket error or URLError.reason to a safe service error."""
    if isinstance(reason, TimeoutError):
        return ServiceTimeoutError(f"{service_name} request timed out")
    if isinstance(reason, socket.gaierror):
        return ServiceConnectionError(f"{service_name} hostname could not be resolved")
    if isinstance(reason, ConnectionRefusedError):
        return ServiceConnectionError(f"{service_name} connection refused")
    return ServiceConnectionError(f"{service_name} connection failed")


@contextmanager
def open_response(
    request: urllib.request.Request,
    service_name: str,
    *,
    timeout: float = 30,
    error_details: Callable[[HTTPError], dict] | None = None,
) -> Iterator[HTTPResponse]:
    """Read and decode inside the block. Only the client may opt into safe error details."""
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            yield response
    except HTTPError as error:
        with error:
            details = error_details(error) if error_details else {}
            details["status_code"] = error.code
            reason = HTTPStatus(error.code).phrase if error.code in HTTPStatus else "HTTP error"
            kind = ServiceAuthenticationError if error.code == 401 else ServiceError
            raise kind(f"{service_name} HTTP {error.code} {reason}", details=details) from error
    except URLError as error:
        raise translate_transport_error(error.reason, service_name) from error
    except OSError as error:
        raise translate_transport_error(error, service_name) from error
    except (HTTPException, json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ServiceError(f"Invalid response from {service_name}") from error
