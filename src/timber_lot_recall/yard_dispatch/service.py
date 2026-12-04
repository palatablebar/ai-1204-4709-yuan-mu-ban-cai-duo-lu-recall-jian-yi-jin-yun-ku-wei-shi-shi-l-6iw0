"""Service facade for M4 yard_dispatch."""

from __future__ import annotations

from typing import Any

from timber_lot_recall.core.yard_vault import StateSnapshot, YardVault
from timber_lot_recall.lumber_parser.contracts import ParsedSourcingQuery, TimberLotSpec
from timber_lot_recall.quarantine_block.contracts import QuarantineVerdict
from timber_lot_recall.yard_dispatch.bay_timeline import evaluate_yard_dispatch_gate
from timber_lot_recall.yard_dispatch.contracts import DispatchFilterSummary, YardBayState


def bay_from_row(row: dict[str, Any]) -> YardBayState:
    return YardBayState(
        bay_id=str(row["bay_id"]),
        port_name=str(row["port_name"]),
        region_code=str(row["region_code"]),
        frozen=bool(row["frozen"]),
        freeze_reason=str(row.get("freeze_reason", "")),
        max_crane_load_m3=float(row["max_crane_load_m3"]),
        available_trucks=int(row["available_trucks"]),
        truck_capacity_m3=float(row["truck_capacity_m3"]),
        fumigation_chamber_ready=bool(row.get("fumigation_chamber_ready", False)),
        updated_at=str(row.get("updated_at", "")),
        revision=int(row.get("revision", 1)),
    )


class YardDispatchService:
    """Manages yard bay freeze states, operational capacity checks, and PiT feature assembly."""

    def __init__(self, vault: YardVault) -> None:
        self.vault = vault

    def load_bays(self) -> dict[str, YardBayState]:
        return {row["bay_id"]: bay_from_row(row) for row in self.vault.list_yard_bays()}

    def freeze_bay(
        self,
        bay_id: str,
        reason: str,
        frozen: bool = True,
        now_epoch: int | None = None,
    ) -> tuple[StateSnapshot, int]:
        return self.vault.set_bay_freeze(
            bay_id=bay_id,
            frozen=frozen,
            reason=reason,
            now_epoch=now_epoch,
        )

    def filter_and_assemble(
        self,
        query: ParsedSourcingQuery,
        lots: list[TimberLotSpec],
        verdicts_by_lot: dict[str, QuarantineVerdict],
        explicit_telemetry: list[dict[str, Any]] | None = None,
        include_consolidation_pool: bool = False,
    ) -> DispatchFilterSummary:
        bays = self.load_bays()
        snap = self.vault.get_state_snapshot()
        lot_ids = [lot.lot_id for lot in lots]
        telemetry = (
            explicit_telemetry
            if explicit_telemetry is not None
            else self.vault.query_telemetry_pit(lot_ids=lot_ids, cutoff_epoch=query.query_ts_epoch)
        )
        return evaluate_yard_dispatch_gate(
            query=query,
            lots=lots,
            bays_by_id=bays,
            verdicts_by_lot=verdicts_by_lot,
            telemetry_events=telemetry,
            yard_revision=snap.yard_revision,
            include_consolidation_pool=include_consolidation_pool,
        )
