"""Structured error reporting compatible with ValueError expectations."""

from __future__ import annotations

from typing import Any


class HelperError(ValueError):
    """Domain validation error carrying machine-readable code and details."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "VALIDATION_ERROR",
        **details: Any,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.details = {k: v for k, v in details.items() if v is not None}

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "error": "Candle review unavailable",
            "error_code": self.code,
            "message": self.message,
        }
        if self.details:
            payload["details"] = self.details
        return payload


def require(ok: Any, message: str, *, code: str = "VALIDATION_ERROR", **details: Any) -> None:
    if not ok:
        raise HelperError(message, code=code, **details)
