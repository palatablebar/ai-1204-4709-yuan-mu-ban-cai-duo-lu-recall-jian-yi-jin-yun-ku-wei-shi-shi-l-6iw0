"""Public contracts for forestry quarantine embargo arbitration and window overlap checks."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class QuarantineRule:
    """Versioned forestry quarantine or origin movement rule with half-open effective window."""

    rule_id: str
    version: int
    species_pattern: str
    origin_pattern: str
    cut_form_pattern: str
    action: str
    priority: int
    pest_code: str
    requires_kiln_dried_exemption: bool
    effective_start_epoch: int
    effective_end_epoch: int
    effective_start_iso: str
    effective_end_iso: str
    authority: str = ""
    reason: str = ""
    active: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "version": self.version,
            "species_pattern": self.species_pattern,
            "origin_pattern": self.origin_pattern,
            "cut_form_pattern": self.cut_form_pattern,
            "action": self.action,
            "priority": self.priority,
            "pest_code": self.pest_code,
            "requires_kiln_dried_exemption": self.requires_kiln_dried_exemption,
            "effective_start_iso": self.effective_start_iso,
            "effective_end_iso": self.effective_end_iso,
            "authority": self.authority,
            "reason": self.reason,
            "active": self.active,
        }


@dataclass(frozen=True)
class WindowOverlapConflict:
    """Detected effective-window overlap between two active quarantine rules on intersecting scopes."""

    rule_a_id: str
    rule_b_id: str
    rule_a_action: str
    rule_b_action: str
    rule_a_priority: int
    rule_b_priority: int
    overlap_start_iso: str
    overlap_end_iso: str
    conflict_type: str
    winning_rule_id: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_a_id": self.rule_a_id,
            "rule_b_id": self.rule_b_id,
            "rule_a_action": self.rule_a_action,
            "rule_b_action": self.rule_b_action,
            "rule_a_priority": self.rule_a_priority,
            "rule_b_priority": self.rule_b_priority,
            "overlap_start_iso": self.overlap_start_iso,
            "overlap_end_iso": self.overlap_end_iso,
            "conflict_type": self.conflict_type,
            "winning_rule_id": self.winning_rule_id,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class QuarantineVerdict:
    """Order-invariant quarantine decision for a single timber lot at a locked query timestamp."""

    lot_id: str
    allowed: bool
    action: str
    winning_rule_id: str | None
    winning_priority: int | None
    matched_rule_ids: tuple[str, ...]
    requires_fumigation_chamber: bool
    reason: str
    overlap_conflicts: tuple[WindowOverlapConflict, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "allowed": self.allowed,
            "action": self.action,
            "winning_rule_id": self.winning_rule_id,
            "winning_priority": self.winning_priority,
            "matched_rule_ids": list(self.matched_rule_ids),
            "requires_fumigation_chamber": self.requires_fumigation_chamber,
            "reason": self.reason,
            "overlap_conflicts": [c.to_dict() for c in self.overlap_conflicts],
        }


@dataclass(frozen=True)
class QuarantineBatchReport:
    """Batch quarantine evaluation result across recalled timber lots."""

    query_ts_iso: str
    embargo_revision: int
    verdicts: dict[str, QuarantineVerdict]
    global_overlaps: tuple[WindowOverlapConflict, ...] = field(default_factory=tuple)
    blocked_lot_ids: tuple[str, ...] = field(default_factory=tuple)
    allowed_lot_ids: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_ts_iso": self.query_ts_iso,
            "embargo_revision": self.embargo_revision,
            "blocked_lot_ids": list(self.blocked_lot_ids),
            "allowed_lot_ids": list(self.allowed_lot_ids),
            "global_overlaps": [c.to_dict() for c in self.global_overlaps],
            "verdicts": {lid: v.to_dict() for lid, v in self.verdicts.items()},
        }
