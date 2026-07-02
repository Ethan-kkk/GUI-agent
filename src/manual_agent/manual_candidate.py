from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from manual_agent.evaluator import now_iso
from manual_agent.manual_manager import ManualManager


@dataclass
class ManualCandidate:
    candidate_id: str
    target_manual: str
    summary: str
    proposed_patch: dict[str, Any]
    evidence: dict[str, Any] = field(default_factory=dict)
    confidence: float = 0.0
    fingerprint: str | None = None
    status: str = "pending"
    created_at: str = field(default_factory=now_iso)
    updated_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ManualCandidateManager:
    """Store proposed manual updates until an agent or user explicitly applies them."""

    def __init__(
        self,
        log_path: str | Path = "logs/manual_candidates.jsonl",
        status_path: str | Path = "logs/manual_candidate_status.json",
        manual_manager: ManualManager | None = None,
    ) -> None:
        self.log_path = Path(log_path)
        self.status_path = Path(status_path)
        self.manual_manager = manual_manager or ManualManager()
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.status_path.parent.mkdir(parents=True, exist_ok=True)

    def create(
        self,
        target_manual: str,
        summary: str,
        proposed_patch: dict[str, Any],
        evidence: dict[str, Any] | None = None,
        confidence: float = 0.0,
        fingerprint: str | None = None,
    ) -> ManualCandidate:
        if fingerprint:
            existing = self.find_pending_by_fingerprint(fingerprint)
            if existing:
                return ManualCandidate(**existing)
        candidate = ManualCandidate(
            candidate_id=str(uuid.uuid4()),
            target_manual=target_manual,
            summary=summary,
            proposed_patch=proposed_patch,
            evidence=evidence or {},
            confidence=confidence,
            fingerprint=fingerprint,
        )
        with self.log_path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(candidate.to_dict(), ensure_ascii=False) + "\n")
        return candidate

    def find_pending_by_fingerprint(self, fingerprint: str) -> dict[str, Any] | None:
        for candidate in self.list(include_resolved=False):
            if candidate.get("fingerprint") == fingerprint:
                return candidate
        return None

    def list(self, include_resolved: bool = False) -> list[dict[str, Any]]:
        statuses = self._read_statuses()
        candidates: list[dict[str, Any]] = []
        if not self.log_path.exists():
            return candidates
        with self.log_path.open("r", encoding="utf-8") as file:
            for line in file:
                if not line.strip():
                    continue
                candidate = json.loads(line)
                status = statuses.get(candidate["candidate_id"], {}).get(
                    "status",
                    candidate.get("status", "pending"),
                )
                candidate["status"] = status
                if include_resolved or status == "pending":
                    candidates.append(candidate)
        return candidates

    def get(self, candidate_id: str) -> dict[str, Any]:
        for candidate in self.list(include_resolved=True):
            if candidate["candidate_id"] == candidate_id:
                return candidate
        raise KeyError(f"Manual candidate not found: {candidate_id}")

    def reject(self, candidate_id: str, reason: str | None = None) -> dict[str, Any]:
        candidate = self.get(candidate_id)
        self._set_status(candidate_id, "rejected", {"reason": reason})
        candidate["status"] = "rejected"
        candidate["reject_reason"] = reason
        return candidate

    def apply(self, candidate_id: str) -> dict[str, Any]:
        candidate = self.get(candidate_id)
        if candidate.get("status") != "pending":
            raise ValueError(f"Candidate is not pending: {candidate_id}")

        patch = candidate.get("proposed_patch") or {}
        operation = patch.get("operation")
        target_manual = patch.get("target_manual") or candidate["target_manual"]
        manual = self.manual_manager.read_manual(target_manual)

        if operation == "append_step":
            step = patch.get("step")
            if not isinstance(step, dict):
                raise ValueError("append_step candidate requires proposed_patch.step")
            manual.setdefault("steps", []).append(step)
        elif operation == "merge_selectors":
            selectors = patch.get("selectors")
            if not isinstance(selectors, dict):
                raise ValueError("merge_selectors candidate requires proposed_patch.selectors")
            manual_selectors = manual.setdefault("selectors", {})
            for key, value in selectors.items():
                manual_selectors[key] = value
        elif operation == "create_manual":
            manual_data = patch.get("manual_data")
            if not isinstance(manual_data, dict):
                raise ValueError("create_manual candidate requires proposed_patch.manual_data")
            # Write as a brand-new manual file
            target_manual = patch.get("manual_name") or candidate["target_manual"]
            self.manual_manager.write_manual(target_manual, manual_data)
        else:
            raise ValueError(f"Unsupported manual candidate operation: {operation}")

        path = self.manual_manager.write_manual(target_manual, manual)
        self._set_status(candidate_id, "applied", {"path": str(path)})
        candidate["status"] = "applied"
        candidate["applied_path"] = str(path)
        return candidate

    def _read_statuses(self) -> dict[str, Any]:
        if not self.status_path.exists():
            return {}
        return json.loads(self.status_path.read_text(encoding="utf-8") or "{}")

    def _set_status(
        self,
        candidate_id: str,
        status: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        statuses = self._read_statuses()
        statuses[candidate_id] = {
            "status": status,
            "updated_at": now_iso(),
            **(metadata or {}),
        }
        self.status_path.write_text(
            json.dumps(statuses, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
