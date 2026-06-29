from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


TokenUsage = int | dict[str, int]


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")


@dataclass
class TaskRunRecord:
    task_name: str
    start_time: str
    end_time: str | None = None
    duration: float | None = None
    token_usage: TokenUsage = 0
    success: bool = False
    error_message: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def start(cls, task_name: str, metadata: dict[str, Any] | None = None) -> "TaskRunRecord":
        return cls(task_name=task_name, start_time=now_iso(), metadata=metadata or {})

    def finish(
        self,
        success: bool,
        token_usage: TokenUsage = 0,
        error_message: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> "TaskRunRecord":
        self.end_time = now_iso()
        started_at = datetime.fromisoformat(self.start_time)
        ended_at = datetime.fromisoformat(self.end_time)
        self.duration = round((ended_at - started_at).total_seconds(), 3)
        self.success = success
        self.token_usage = token_usage
        self.error_message = error_message
        if metadata:
            self.metadata.update(metadata)
        return self

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class Evaluator:
    """Append-only JSONL evaluator log writer."""

    def __init__(self, log_path: str | Path = "logs/evaluator_runs.jsonl") -> None:
        self.log_path = Path(log_path)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def start_run(self, task_name: str, metadata: dict[str, Any] | None = None) -> TaskRunRecord:
        return TaskRunRecord.start(task_name=task_name, metadata=metadata)

    def finish_run(
        self,
        record: TaskRunRecord,
        success: bool,
        token_usage: TokenUsage = 0,
        error_message: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> TaskRunRecord:
        record.finish(
            success=success,
            token_usage=token_usage,
            error_message=error_message,
            metadata=metadata,
        )
        self.write(record)
        return record

    def write(self, record: TaskRunRecord) -> None:
        with self.log_path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record.to_dict(), ensure_ascii=False) + "\n")
