"""Errors of the Ister client."""

from __future__ import annotations


class IsterError(Exception):
    """Base class."""


class IsterConnectionError(IsterError):
    """The server or the login provider did not answer."""


class IsterAuthError(IsterError):
    """The login is gone or was refused; the user has to log in again."""


class IsterNotAServerError(IsterError):
    """The address answers, but not as an Ister server."""


class IsterDeviceFlowUnsupported(IsterError):
    """The login provider has no device authorization flow for this client."""


class IsterGraphQLError(IsterError):
    """The server answered a GraphQL request with errors."""
