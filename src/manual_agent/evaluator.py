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


@dataclass
class StepRunRecord:
    step_name: str
    start_time: str
    end_time: str | None = None
    duration: float | None = None
    success: bool = False
    error_message: str | None = None
    selector_used: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def start(
        cls,
        step_name: str,
        selector_used: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> "StepRunRecord":
        return cls(
            step_name=step_name,
            selector_used=selector_used,
            start_time=now_iso(),
            metadata=metadata or {},
        )

    def finish(
        self,
        success: bool,
        error_message: str | None = None,
        selector_used: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> "StepRunRecord":
        self.end_time = now_iso()
        started_at = datetime.fromisoformat(self.start_time)
        ended_at = datetime.fromisoformat(self.end_time)
        self.duration = round((ended_at - started_at).total_seconds(), 3)
        self.success = success
        self.error_message = error_message
        if selector_used is not None:
            self.selector_used = selector_used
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


class StepLogger:
    """Append-only JSONL writer for per-step automation diagnostics."""

    def __init__(self, log_path: str | Path = "logs/step_runs.jsonl") -> None:
        self.log_path = Path(log_path)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def start_step(
        self,
        step_name: str,
        selector_used: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> StepRunRecord:
        return StepRunRecord.start(
            step_name=step_name,
            selector_used=selector_used,
            metadata=metadata,
        )

    def finish_step(
        self,
        record: StepRunRecord,
        success: bool,
        error_message: str | None = None,
        selector_used: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> StepRunRecord:
        record.finish(
            success=success,
            error_message=error_message,
            selector_used=selector_used,
            metadata=metadata,
        )
        self.write(record)
        return record

    def write(self, record: StepRunRecord) -> None:
        with self.log_path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record.to_dict(), ensure_ascii=False) + "\n")


@dataclass
class ExperimentRunRecord:
    mode: str
    run_id: int
    task_name: str
    start_time: str
    end_time: str | None = None
    duration: float | None = None
    token_usage: TokenUsage = 0
    success: bool = False
    failed_step: str | None = None
    error_message: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def start(
        cls,
        mode: str,
        run_id: int,
        task_name: str,
        metadata: dict[str, Any] | None = None,
    ) -> "ExperimentRunRecord":
        return cls(
            mode=mode,
            run_id=run_id,
            task_name=task_name,
            start_time=now_iso(),
            metadata=metadata or {},
        )

    def finish(
        self,
        success: bool,
        token_usage: TokenUsage = 0,
        failed_step: str | None = None,
        error_message: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> "ExperimentRunRecord":
        self.end_time = now_iso()
        started_at = datetime.fromisoformat(self.start_time)
        ended_at = datetime.fromisoformat(self.end_time)
        self.duration = round((ended_at - started_at).total_seconds(), 3)
        self.success = success
        self.token_usage = token_usage
        self.failed_step = failed_step
        self.error_message = error_message
        if metadata:
            self.metadata.update(metadata)
        return self

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ExperimentLogger:
    """Append-only JSONL writer for baseline/manual comparison runs."""

    def __init__(self, log_path: str | Path = "logs/experiment_results.jsonl") -> None:
        self.log_path = Path(log_path)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def start_run(
        self,
        mode: str,
        run_id: int,
        task_name: str,
        metadata: dict[str, Any] | None = None,
    ) -> ExperimentRunRecord:
        return ExperimentRunRecord.start(
            mode=mode,
            run_id=run_id,
            task_name=task_name,
            metadata=metadata,
        )

    def finish_run(
        self,
        record: ExperimentRunRecord,
        success: bool,
        token_usage: TokenUsage = 0,
        failed_step: str | None = None,
        error_message: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ExperimentRunRecord:
        record.finish(
            success=success,
            token_usage=token_usage,
            failed_step=failed_step,
            error_message=error_message,
            metadata=metadata,
        )
        self.write(record)
        return record

    def write(self, record: ExperimentRunRecord) -> None:
        with self.log_path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record.to_dict(), ensure_ascii=False) + "\n")


@dataclass
class ToolCallRecord:
    run_id: str
    tool_name: str
    arguments: dict[str, Any]
    start_time: str
    end_time: str | None = None
    duration: float | None = None
    success: bool = False
    skipped: bool = False
    error_message: str | None = None
    screenshot_on_failure: str | None = None
    llm_enabled: bool = False
    llm_calls: int = 0
    token_usage: TokenUsage = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def start(
        cls,
        run_id: str,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> "ToolCallRecord":
        return cls(
            run_id=run_id,
            tool_name=tool_name,
            arguments=arguments or {},
            start_time=now_iso(),
            metadata=metadata or {},
        )

    def finish(
        self,
        success: bool,
        skipped: bool = False,
        error_message: str | None = None,
        screenshot_on_failure: str | None = None,
        llm_enabled: bool = False,
        llm_calls: int = 0,
        token_usage: TokenUsage = 0,
        metadata: dict[str, Any] | None = None,
    ) -> "ToolCallRecord":
        self.end_time = now_iso()
        started_at = datetime.fromisoformat(self.start_time)
        ended_at = datetime.fromisoformat(self.end_time)
        self.duration = round((ended_at - started_at).total_seconds(), 3)
        self.success = success
        self.skipped = skipped
        self.error_message = error_message
        self.screenshot_on_failure = screenshot_on_failure
        self.llm_enabled = llm_enabled
        self.llm_calls = llm_calls
        self.token_usage = token_usage
        if metadata:
            self.metadata.update(metadata)
        return self

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ToolCallLogger:
    """Append-only JSONL writer for externally callable MCP tool operations."""

    def __init__(self, log_path: str | Path = "logs/tool_calls.jsonl") -> None:
        self.log_path = Path(log_path)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def start_call(
        self,
        run_id: str,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ToolCallRecord:
        return ToolCallRecord.start(
            run_id=run_id,
            tool_name=tool_name,
            arguments=arguments,
            metadata=metadata,
        )

    def finish_call(
        self,
        record: ToolCallRecord,
        success: bool,
        skipped: bool = False,
        error_message: str | None = None,
        screenshot_on_failure: str | None = None,
        llm_enabled: bool = False,
        llm_calls: int = 0,
        token_usage: TokenUsage = 0,
        metadata: dict[str, Any] | None = None,
    ) -> ToolCallRecord:
        record.finish(
            success=success,
            skipped=skipped,
            error_message=error_message,
            screenshot_on_failure=screenshot_on_failure,
            llm_enabled=llm_enabled,
            llm_calls=llm_calls,
            token_usage=token_usage,
            metadata=metadata,
        )
        self.write(record)
        return record

    def write(self, record: ToolCallRecord) -> None:
        with self.log_path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record.to_dict(), ensure_ascii=False) + "\n")
