"""Order-invariant quarantine rule arbitration, half-open interval checks, and overlap detection."""

from __future__ import annotations

from timber_lot_recall.core.yard_vault import format_iso_utc
from timber_lot_recall.lumber_parser.contracts import TimberLotSpec
from timber_lot_recall.quarantine_block.contracts import (
    QuarantineRule,
    QuarantineVerdict,
    WindowOverlapConflict,
)

DEFAULT_ACTION_SEVERITY: dict[str, int] = {
    "EMBARGO": 40,
    "FUMIGATION_HOLD": 30,
    "INSPECTION_PASS": 20,
    "EXEMPT": 10,
}

BLOCKING_ACTIONS = {"EMBARGO"}
ALLOW_ACTIONS = {"INSPECTION_PASS", "EXEMPT"}


def pattern_matches_value(pattern: str, value: str) -> bool:
    pat = pattern.strip().lower()
    val = value.strip().lower()
    if pat in {"*", "all"}:
        return True
    if pat.endswith("*"):
        return val.startswith(pat[:-1])
    return pat == val


def patterns_intersect(pat_a: str, pat_b: str) -> bool:
    a = pat_a.strip().lower()
    b = pat_b.strip().lower()
    if a in {"*", "all"} or b in {"*", "all"}:
        return True
    if a.endswith("*") and b.endswith("*"):
        pa, pb = a[:-1], b[:-1]
        return pa.startswith(pb) or pb.startswith(pa)
    if a.endswith("*"):
        return b.startswith(a[:-1])
    if b.endswith("*"):
        return a.startswith(b[:-1])
    return a == b


def is_effective_at(rule: QuarantineRule, query_ts_epoch: int) -> bool:
    """Half-open interval [effective_start_epoch, effective_end_epoch) membership test."""
    if not rule.active:
        return False
    return rule.effective_start_epoch <= query_ts_epoch < rule.effective_end_epoch


def rule_applies_to_lot(rule: QuarantineRule, lot: TimberLotSpec, query_ts_epoch: int) -> bool:
    if not is_effective_at(rule, query_ts_epoch):
        return False
    if not pattern_matches_value(rule.species_pattern, lot.species_latin):
        return False
    if not pattern_matches_value(rule.origin_pattern, lot.origin_region):
        return False
    if not pattern_matches_value(rule.cut_form_pattern, lot.cut_form):
        return False
    if rule.action == "EXEMPT" and rule.requires_kiln_dried_exemption:
        if not (lot.kiln_dried and lot.moisture_pct <= 15.0):
            return False
    return True


def rule_arbitration_key(
    rule: QuarantineRule, action_severity: dict[str, int] | None = None
) -> tuple[int, int, int, str]:
    """Deterministic priority tuple guaranteeing order-invariant multi-rule arbitration."""
    sev_map = action_severity or DEFAULT_ACTION_SEVERITY
    return (
        -int(rule.priority),
        -int(sev_map.get(rule.action, 0)),
        -int(rule.version),
        rule.rule_id,
    )


def detect_window_overlaps(
    rules: list[QuarantineRule],
    action_severity: dict[str, int] | None = None,
) -> list[WindowOverlapConflict]:
    """Detect overlapping half-open effective windows across rules with intersecting scopes."""
    active_rules = sorted(
        (rule for rule in rules if rule.active),
        key=lambda r: r.rule_id,
    )
    overlaps: list[WindowOverlapConflict] = []
    for idx in range(len(active_rules)):
        for jdx in range(idx + 1, len(active_rules)):
            r1 = active_rules[idx]
            r2 = active_rules[jdx]
            if not (
                patterns_intersect(r1.species_pattern, r2.species_pattern)
                and patterns_intersect(r1.origin_pattern, r2.origin_pattern)
                and patterns_intersect(r1.cut_form_pattern, r2.cut_form_pattern)
            ):
                continue
            ov_start = max(r1.effective_start_epoch, r2.effective_start_epoch)
            ov_end = min(r1.effective_end_epoch, r2.effective_end_epoch)
            if ov_start >= ov_end:
                continue
            winner = min(r1, r2, key=lambda r: rule_arbitration_key(r, action_severity))
            opposing = (
                (r1.action in BLOCKING_ACTIONS and r2.action in ALLOW_ACTIONS)
                or (r2.action in BLOCKING_ACTIONS and r1.action in ALLOW_ACTIONS)
                or (r1.action != r2.action)
            )
            conflict_type = "OPPOSING_ACTION_CONFLICT" if opposing else "REDUNDANT_OVERLAP"
            detail = (
                f"{r1.rule_id}({r1.action},p={r1.priority}) vs "
                f"{r2.rule_id}({r2.action},p={r2.priority}) overlap on "
                f"[{format_iso_utc(ov_start)}, {format_iso_utc(ov_end)}); "
                f"winner={winner.rule_id}"
            )
            overlaps.append(
                WindowOverlapConflict(
                    rule_a_id=r1.rule_id,
                    rule_b_id=r2.rule_id,
                    rule_a_action=r1.action,
                    rule_b_action=r2.action,
                    rule_a_priority=r1.priority,
                    rule_b_priority=r2.priority,
                    overlap_start_iso=format_iso_utc(ov_start),
                    overlap_end_iso=format_iso_utc(ov_end),
                    conflict_type=conflict_type,
                    winning_rule_id=winner.rule_id,
                    detail=detail,
                )
            )
    return overlaps


def arbitrate_lot_quarantine(
    lot: TimberLotSpec,
    rules: list[QuarantineRule],
    query_ts_epoch: int,
    action_severity: dict[str, int] | None = None,
) -> QuarantineVerdict:
    """Evaluate all matching active rules for a timber lot using order-independent priority."""
    matched = [rule for rule in rules if rule_applies_to_lot(rule, lot, query_ts_epoch)]
    if not matched:
        return QuarantineVerdict(
            lot_id=lot.lot_id,
            allowed=True,
            action="CLEAR",
            winning_rule_id=None,
            winning_priority=None,
            matched_rule_ids=(),
            requires_fumigation_chamber=False,
            reason="No active quarantine embargo matched at locked query timestamp",
            overlap_conflicts=(),
        )

    ordered = sorted(matched, key=lambda r: rule_arbitration_key(r, action_severity))
    winner = ordered[0]
    lot_overlaps = tuple(detect_window_overlaps(matched, action_severity))

    if winner.action == "EMBARGO":
        allowed = False
        requires_fumigation = False
        reason = f"Blocked by embargo {winner.rule_id} (priority={winner.priority}): {winner.reason}"
    elif winner.action == "FUMIGATION_HOLD":
        allowed = True
        requires_fumigation = True
        reason = (
            f"Conditional hold {winner.rule_id} (priority={winner.priority}): "
            f"requires yard fumigation chamber before dispatch"
        )
    else:
        allowed = True
        requires_fumigation = False
        reason = f"Cleared by rule {winner.rule_id} ({winner.action}, priority={winner.priority})"

    return QuarantineVerdict(
        lot_id=lot.lot_id,
        allowed=allowed,
        action=winner.action,
        winning_rule_id=winner.rule_id,
        winning_priority=winner.priority,
        matched_rule_ids=tuple(rule.rule_id for rule in ordered),
        requires_fumigation_chamber=requires_fumigation,
        reason=reason,
        overlap_conflicts=lot_overlaps,
    )
