"""接口错误：和平台网关同一种返回形状 {"error": {"code", "message", ...}}，前端不用分两套。"""
from __future__ import annotations


class ApiError(Exception):
    def __init__(self, code: str, message: str, status: int = 400, **extra):
        super().__init__(message)
        self.code, self.message, self.status, self.extra = code, message, status, extra

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, **self.extra}
