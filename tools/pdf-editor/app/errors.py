"""The one error type the API raises. It pickles, so worker processes can raise it too."""
from __future__ import annotations


class ApiError(Exception):
    def __init__(self, status: int, detail: str, code: str | None = None):
        super().__init__(status, detail, code)
        self.status = status
        self.detail = detail
        self.code = code

    def body(self) -> dict:
        out = {"detail": self.detail}
        if self.code:
            out["code"] = self.code
        return out
