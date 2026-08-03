"""Structured tool errors returned to investigators."""

from __future__ import annotations


class ToolError(Exception):
    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable

    def as_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "retryable": self.retryable}


def not_found(what: str) -> ToolError:
    # Same answer for "does not exist" and "belongs to someone else".
    return ToolError("NOT_FOUND", f"no such {what} in this case")
