"""Service facade for M3 quarantine_block."""

from __future__ import annotations

from typing import Any

from timber_lot_recall.core.yard_vault import StateSnapshot, YardVault, format_iso_utc, parse_iso_utc
from timber_lot_recall.lumber_parser.contracts import TimberLotSpec
from timber_lot_recall.quarantine_block.contracts import (
    QuarantineBatchReport,
    QuarantineRule,
    QuarantineVerdict,
    WindowOverlapConflict,
)
from timber_lot_recall.quarantine_block.embargo_arbiter import (
    DEFAULT_ACTION_SEVERITY,
    arbitrate_lot_quarantine,
    detect_window_overlaps,
)


def rule_from_row(row: dict[str, Any]) -> QuarantineRule:
    start_epoch = (
        int(row["effective_start_epoch"])
        if "effective_start_epoch" in row
        else parse_iso_utc(row["effective_start"])
    )
    end_epoch = (
        int(row["effective_end_epoch"])
        if "effective_end_epoch" in row
        else parse_iso_utc(row["effective_end"])
    )
    return QuarantineRule(
        rule_id=str(row["rule_id"]),
        version=int(row.get("version", 1)),
        species_pattern=str(row["species_pattern"]),
        origin_pattern=str(row["origin_pattern"]),
        cut_form_pattern=str(row.get("cut_form_pattern", "*")),
        action=str(row["action"]).strip().upper(),
        priority=int(row["priority"]),
        pest_code=str(row.get("pest_code", "")),
        requires_kiln_dried_exemption=bool(row.get("requires_kiln_dried_exemption", False)),
        effective_start_epoch=start_epoch,
        effective_end_epoch=end_epoch,
        effective_start_iso=str(row.get("effective_start_iso") or format_iso_utc(start_epoch)),
        effective_end_iso=str(row.get("effective_end_iso") or format_iso_utc(end_epoch)),
        authority=str(row.get("authority", "")),
        reason=str(row.get("reason", "")),
        active=bool(row.get("active", True)),
    )


class QuarantineBlockService:
    """Manages versioned forestry quarantine rules and evaluates timber lots."""

    def __init__(self, vault: YardVault, policy: dict[str, Any] | None = None) -> None:
        self.vault = vault
        q_cfg = (policy or {}).get("quarantine", {})
        self.action_severity = dict(q_cfg.get("action_severity", DEFAULT_ACTION_SEVERITY))

    def load_rules(self, active_only: bool = True) -> list[QuarantineRule]:
        return [rule_from_row(row) for row in self.vault.list_quarantine_rules(active_only=active_only)]

    def issue_embargo(
        self, rule_payload: dict[str, Any], now_epoch: int | None = None
    ) -> tuple[StateSnapshot, int, list[WindowOverlapConflict]]:
        snapshot, invalidated_caches = self.vault.upsert_quarantine_rule(
            rule_payload, now_epoch=now_epoch
        )
        overlaps = detect_window_overlaps(self.load_rules(active_only=True), self.action_severity)
        return snapshot, invalidated_caches, overlaps

    def evaluate_lots(
        self,
        lots: list[TimberLotSpec],
        query_ts_epoch: int,
        explicit_rules: list[QuarantineRule] | None = None,
    ) -> QuarantineBatchReport:
        rules = explicit_rules if explicit_rules is not None else self.load_rules(active_only=True)
        snap = self.vault.get_state_snapshot()
        global_overlaps = tuple(detect_window_overlaps(rules, self.action_severity))
        verdicts: dict[str, QuarantineVerdict] = {}
        blocked: list[str] = []
        allowed: list[str] = []

        for lot in lots:
            verdict = arbitrate_lot_quarantine(
                lot=lot,
                rules=rules,
                query_ts_epoch=query_ts_epoch,
                action_severity=self.action_severity,
            )
            verdicts[lot.lot_id] = verdict
            if verdict.allowed:
                allowed.append(lot.lot_id)
            else:
                blocked.append(lot.lot_id)

        return QuarantineBatchReport(
            query_ts_iso=format_iso_utc(query_ts_epoch),
            embargo_revision=snap.embargo_revision,
            verdicts=verdicts,
            global_overlaps=global_overlaps,
            blocked_lot_ids=tuple(blocked),
            allowed_lot_ids=tuple(allowed),
        )
