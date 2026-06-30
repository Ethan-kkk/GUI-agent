from __future__ import annotations

import json
from pathlib import Path
from typing import Any


ManualData = dict[str, Any]


class ManualManager:
    """Read and write YAML/JSON operation manuals."""

    SUPPORTED_SUFFIXES = {".yaml", ".yml", ".json"}

    def __init__(self, manual_dir: str | Path = "manuals") -> None:
        self.manual_dir = Path(manual_dir)

    def list_manuals(self) -> list[Path]:
        if not self.manual_dir.exists():
            return []
        return sorted(
            path
            for path in self.manual_dir.rglob("*")
            if path.is_file() and path.suffix.lower() in self.SUPPORTED_SUFFIXES
        )

    def resolve_manual_path(self, path_or_name: str | Path) -> Path:
        candidate = Path(path_or_name)
        if candidate.exists():
            return candidate
        if candidate.is_absolute():
            return candidate
        if candidate.parent != Path("."):
            manual_path = self.manual_dir / candidate
            if manual_path.exists():
                return manual_path
            if manual_path.suffix:
                return manual_path
            for suffix in (".yaml", ".yml", ".json"):
                suffixed_path = self.manual_dir / f"{candidate}{suffix}"
                if suffixed_path.exists():
                    return suffixed_path
            return self.manual_dir / f"{candidate}.yaml"

        if candidate.suffix:
            manual_path = self.manual_dir / candidate
            if manual_path.exists():
                return manual_path
            return manual_path

        for suffix in (".yaml", ".yml", ".json"):
            manual_path = self.manual_dir / f"{candidate.name}{suffix}"
            if manual_path.exists():
                return manual_path
        return self.manual_dir / f"{candidate.name}.yaml"

    def read_manual(self, path_or_name: str | Path) -> ManualData:
        path = self.resolve_manual_path(path_or_name)
        if not path.exists():
            raise FileNotFoundError(f"Manual not found: {path}")
        if path.suffix.lower() not in self.SUPPORTED_SUFFIXES:
            raise ValueError(f"Unsupported manual format: {path.suffix}")

        text = path.read_text(encoding="utf-8")
        if path.suffix.lower() == ".json":
            data = json.loads(text)
        else:
            yaml = self._load_yaml_module()
            data = yaml.safe_load(text) or {}

        if not isinstance(data, dict):
            raise ValueError(f"Manual must be a mapping object: {path}")
        return data

    def write_manual(self, path_or_name: str | Path, manual: ManualData) -> Path:
        path = self.resolve_manual_path(path_or_name)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix.lower() not in self.SUPPORTED_SUFFIXES:
            raise ValueError(f"Unsupported manual format: {path.suffix}")

        if path.suffix.lower() == ".json":
            path.write_text(
                json.dumps(manual, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        else:
            yaml = self._load_yaml_module()
            path.write_text(
                yaml.safe_dump(manual, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )
        return path

    def get_steps(self, task_name: str, manual_name: str | Path | None = None) -> list[dict[str, Any]]:
        manual = self.read_manual(manual_name) if manual_name else self.find_manual_by_task(task_name)
        if not manual:
            return []
        steps = manual.get("steps", [])
        if not isinstance(steps, list):
            raise ValueError(f"Manual steps must be a list for task: {task_name}")
        return steps

    def find_manual_by_task(self, task_name: str) -> ManualData | None:
        for path in self.list_manuals():
            manual = self.read_manual(path)
            if manual.get("task_name") == task_name:
                return manual
        return None

    @staticmethod
    def _load_yaml_module() -> Any:
        try:
            import yaml
        except ImportError as exc:
            raise RuntimeError("PyYAML is required for YAML manuals. Install requirements.txt.") from exc
        return yaml
