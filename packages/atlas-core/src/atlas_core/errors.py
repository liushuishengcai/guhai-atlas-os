"""结构化数据错误（需求文档附录 B 第 2 条：数据缺失要明确报出）。

数据源失败时只能返回这些错误，不能返回零值、占位数据，
也不能拿缓存或其他周期的数据冒充实时结果。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class DataError(Exception):
    code: str          # 机器可读，例如 "not_found"、"stale"、"source_failed"
    message: str       # 给人看的说明
    source: str = ""   # 哪个数据源
    evidence: dict = field(default_factory=dict)  # 证据：路径、时刻、记录数等

    def __str__(self) -> str:
        return f"[{self.code}] {self.message} ({self.source})"

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "source": self.source, "evidence": self.evidence}


class NotFound(DataError):
    def __init__(self, message: str, source: str = "", **evidence):
        super().__init__("not_found", message, source, evidence)


class SourceFailed(DataError):
    def __init__(self, message: str, source: str = "", **evidence):
        super().__init__("source_failed", message, source, evidence)
