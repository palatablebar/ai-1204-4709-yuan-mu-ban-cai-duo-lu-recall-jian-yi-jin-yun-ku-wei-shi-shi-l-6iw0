"""SQLite WAL persistence vault for timber lots, quarantine embargoes, bays, telemetry, and cache."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import threading
from typing import Any


def project_root() -> Path:
    return Path(__file__).resolve().parents[3]


def default_policy_path() -> Path:
    env_path = os.environ.get("TIMBER_POLICY_PATH")
    if env_path:
        return Path(env_path)
    return project_root() / "configs" / "timber_policy.json"


def default_sample_dir() -> Path:
    env_dir = os.environ.get("TIMBER_SAMPLE_DIR")
    if env_dir:
        return Path(env_dir)
    return project_root() / "sample_data"


def load_policy(path: str | Path | None = None) -> dict[str, Any]:
    target = Path(path) if path is not None else default_policy_path()
    with target.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def parse_iso_utc(ts: str | int | float) -> int:
    if isinstance(ts, (int, float)):
        return int(ts)
    cleaned = str(ts).strip()
    if not cleaned:
        raise ValueError("Empty timestamp string")
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return int(dt.timestamp())


def format_iso_utc(epoch: int) -> str:
    return datetime.fromtimestamp(int(epoch), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class StateSnapshot:
    embargo_revision: int
    yard_revision: int
    state_digest: str


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS state_meta (
    meta_key TEXT PRIMARY KEY,
    meta_val TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS yard_bays (
    bay_id TEXT PRIMARY KEY,
    port_name TEXT NOT NULL,
    region_code TEXT NOT NULL,
    frozen INTEGER NOT NULL DEFAULT 0,
    freeze_reason TEXT NOT NULL DEFAULT '',
    max_crane_load_m3 REAL NOT NULL,
    available_trucks INTEGER NOT NULL,
    truck_capacity_m3 REAL NOT NULL,
    fumigation_chamber_ready INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS timber_lots (
    lot_id TEXT PRIMARY KEY,
    bay_id TEXT NOT NULL,
    species_latin TEXT NOT NULL,
    species_common TEXT NOT NULL,
    origin_region TEXT NOT NULL,
    cut_form TEXT NOT NULL,
    grade TEXT NOT NULL,
    moisture_pct REAL NOT NULL,
    density_kg_m3 REAL NOT NULL,
    diameter_cm REAL NOT NULL,
    length_m REAL NOT NULL,
    available_volume_m3 REAL NOT NULL,
    unit_price_cny REAL NOT NULL,
    kiln_dried INTEGER NOT NULL DEFAULT 0,
    bark_free INTEGER NOT NULL DEFAULT 0,
    hall_exposure_slot INTEGER NOT NULL DEFAULT 1,
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS quarantine_rules (
    rule_id TEXT PRIMARY KEY,
    version INTEGER NOT NULL DEFAULT 1,
    species_pattern TEXT NOT NULL,
    origin_pattern TEXT NOT NULL,
    cut_form_pattern TEXT NOT NULL DEFAULT '*',
    action TEXT NOT NULL,
    priority INTEGER NOT NULL,
    pest_code TEXT NOT NULL DEFAULT '',
    requires_kiln_dried_exemption INTEGER NOT NULL DEFAULT 0,
    effective_start_epoch INTEGER NOT NULL,
    effective_end_epoch INTEGER NOT NULL,
    effective_start_iso TEXT NOT NULL,
    effective_end_iso TEXT NOT NULL,
    authority TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS dispatch_telemetry (
    event_id TEXT PRIMARY KEY,
    lot_id TEXT NOT NULL,
    event_ts_epoch INTEGER NOT NULL,
    event_ts_iso TEXT NOT NULL,
    event_type TEXT NOT NULL,
    position INTEGER NOT NULL DEFAULT 1,
    value REAL NOT NULL DEFAULT 1.0
);

CREATE INDEX IF NOT EXISTS idx_telemetry_lot_ts
    ON dispatch_telemetry (lot_id, event_ts_epoch);

CREATE TABLE IF NOT EXISTS recall_cache (
    cache_key TEXT PRIMARY KEY,
    query_signature TEXT NOT NULL,
    state_digest TEXT NOT NULL,
    embargo_revision INTEGER NOT NULL,
    yard_revision INTEGER NOT NULL,
    payload_json TEXT NOT NULL,
    created_at_epoch INTEGER NOT NULL,
    invalidated_at_epoch INTEGER,
    status TEXT NOT NULL DEFAULT 'VALID'
);

CREATE INDEX IF NOT EXISTS idx_cache_sig_status
    ON recall_cache (query_signature, status);

CREATE TABLE IF NOT EXISTS audit_vouchers (
    voucher_id TEXT PRIMARY KEY,
    query_id TEXT NOT NULL,
    query_ts_iso TEXT NOT NULL,
    state_digest TEXT NOT NULL,
    status_code TEXT NOT NULL,
    result_count INTEGER NOT NULL,
    blocked_count INTEGER NOT NULL,
    voucher_json TEXT NOT NULL,
    created_at_iso TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS allocation_holds (
    hold_id TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL,
    query_signature TEXT NOT NULL,
    state_digest TEXT NOT NULL,
    lot_id TEXT NOT NULL,
    bay_id TEXT NOT NULL,
    rank_no INTEGER NOT NULL,
    volume_m3 REAL NOT NULL,
    is_split INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'HELD',
    created_at_epoch INTEGER NOT NULL,
    expires_at_epoch INTEGER NOT NULL,
    revoked_reason TEXT NOT NULL DEFAULT '',
    revoked_at_epoch INTEGER
);

CREATE INDEX IF NOT EXISTS idx_holds_bay_status
    ON allocation_holds (bay_id, status);

CREATE INDEX IF NOT EXISTS idx_holds_sig_digest
    ON allocation_holds (query_signature, state_digest, status);
"""


class YardVault:
    """Thread-safe SQLite WAL repository coordinating cross-module state revisions."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            for key, default_val in (
                ("embargo_revision", "1"),
                ("yard_revision", "1"),
            ):
                conn.execute(
                    "INSERT OR IGNORE INTO state_meta (meta_key, meta_val) VALUES (?, ?)",
                    (key, default_val),
                )
            self._recompute_digest_locked(conn)
            conn.commit()

    def _recompute_digest_locked(self, conn: sqlite3.Connection) -> StateSnapshot:
        meta = dict(conn.execute("SELECT meta_key, meta_val FROM state_meta").fetchall())
        embargo_rev = int(meta.get("embargo_revision", "1"))
        yard_rev = int(meta.get("yard_revision", "1"))
        rules_sig = conn.execute(
            """
            SELECT rule_id, version, action, priority, effective_start_epoch, effective_end_epoch, active
            FROM quarantine_rules ORDER BY rule_id
            """
        ).fetchall()
        bays_sig = conn.execute(
            """
            SELECT bay_id, frozen, available_trucks, max_crane_load_m3, revision
            FROM yard_bays ORDER BY bay_id
            """
        ).fetchall()
        payload = {
            "embargo_revision": embargo_rev,
            "yard_revision": yard_rev,
            "rules": [tuple(row) for row in rules_sig],
            "bays": [tuple(row) for row in bays_sig],
        }
        digest = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:24]
        conn.execute(
            "INSERT OR REPLACE INTO state_meta (meta_key, meta_val) VALUES ('state_digest', ?)",
            (digest,),
        )
        return StateSnapshot(
            embargo_revision=embargo_rev,
            yard_revision=yard_rev,
            state_digest=digest,
        )

    def _invalidate_stale_caches_locked(self, conn: sqlite3.Connection, now_epoch: int) -> int:
        cur = conn.execute(
            """
            UPDATE recall_cache
               SET status = 'INVALIDATED',
                   invalidated_at_epoch = ?
             WHERE status = 'VALID'
            """,
            (int(now_epoch),),
        )
        return cur.rowcount

    def get_state_snapshot(self) -> StateSnapshot:
        with self._lock, self._connect() as conn:
            meta = dict(conn.execute("SELECT meta_key, meta_val FROM state_meta").fetchall())
            if "state_digest" not in meta:
                return self._recompute_digest_locked(conn)
            return StateSnapshot(
                embargo_revision=int(meta.get("embargo_revision", "1")),
                yard_revision=int(meta.get("yard_revision", "1")),
                state_digest=str(meta["state_digest"]),
            )

    def seed_from_sample_dir(self, sample_dir: str | Path | None = None) -> dict[str, int]:
        base = Path(sample_dir) if sample_dir is not None else default_sample_dir()
        baseline_file = base / "baseline_lots_and_bays.json"
        embargo_file = base / "quarantine_embargo_pack.json"
        telemetry_file = base / "historical_dispatch_telemetry.json"

        baseline = json.loads(baseline_file.read_text(encoding="utf-8"))
        embargoes = json.loads(embargo_file.read_text(encoding="utf-8"))
        telemetry = json.loads(telemetry_file.read_text(encoding="utf-8"))

        with self._lock, self._connect() as conn:
            bay_count = 0
            for bay in baseline.get("yard_bays", []):
                conn.execute(
                    """
                    INSERT OR REPLACE INTO yard_bays (
                        bay_id, port_name, region_code, frozen, freeze_reason,
                        max_crane_load_m3, available_trucks, truck_capacity_m3,
                        fumigation_chamber_ready, updated_at, revision
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                    """,
                    (
                        bay["bay_id"],
                        bay["port_name"],
                        bay["region_code"],
                        1 if bay.get("frozen") else 0,
                        bay.get("freeze_reason", ""),
                        float(bay["max_crane_load_m3"]),
                        int(bay["available_trucks"]),
                        float(bay["truck_capacity_m3"]),
                        1 if bay.get("fumigation_chamber_ready") else 0,
                        bay.get("updated_at", "2026-11-01T00:00:00Z"),
                    ),
                )
                bay_count += 1

            lot_count = 0
            for lot in baseline.get("timber_lots", []):
                conn.execute(
                    """
                    INSERT OR REPLACE INTO timber_lots (
                        lot_id, bay_id, species_latin, species_common, origin_region,
                        cut_form, grade, moisture_pct, density_kg_m3, diameter_cm,
                        length_m, available_volume_m3, unit_price_cny, kiln_dried,
                        bark_free, hall_exposure_slot, notes
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        lot["lot_id"],
                        lot["bay_id"],
                        lot["species_latin"],
                        lot["species_common"],
                        lot["origin_region"],
                        lot["cut_form"],
                        lot["grade"],
                        float(lot["moisture_pct"]),
                        float(lot["density_kg_m3"]),
                        float(lot["diameter_cm"]),
                        float(lot["length_m"]),
                        float(lot["available_volume_m3"]),
                        float(lot["unit_price_cny"]),
                        1 if lot.get("kiln_dried") else 0,
                        1 if lot.get("bark_free") else 0,
                        int(lot.get("hall_exposure_slot", 1)),
                        lot.get("notes", ""),
                    ),
                )
                lot_count += 1

            rule_count = 0
            for rule in embargoes.get("rules", []):
                start_epoch = parse_iso_utc(rule["effective_start"])
                end_epoch = parse_iso_utc(rule["effective_end"])
                conn.execute(
                    """
                    INSERT OR REPLACE INTO quarantine_rules (
                        rule_id, version, species_pattern, origin_pattern, cut_form_pattern,
                        action, priority, pest_code, requires_kiln_dried_exemption,
                        effective_start_epoch, effective_end_epoch,
                        effective_start_iso, effective_end_iso, authority, reason, active
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                    """,
                    (
                        rule["rule_id"],
                        int(rule.get("version", 1)),
                        rule["species_pattern"],
                        rule["origin_pattern"],
                        rule.get("cut_form_pattern", "*"),
                        rule["action"],
                        int(rule["priority"]),
                        rule.get("pest_code", ""),
                        1 if rule.get("requires_kiln_dried_exemption") else 0,
                        start_epoch,
                        end_epoch,
                        format_iso_utc(start_epoch),
                        format_iso_utc(end_epoch),
                        rule.get("authority", ""),
                        rule.get("reason", ""),
                    ),
                )
                rule_count += 1

            event_count = 0
            for ev in telemetry.get("events", []):
                ev_epoch = parse_iso_utc(ev["event_ts"])
                conn.execute(
                    """
                    INSERT OR REPLACE INTO dispatch_telemetry (
                        event_id, lot_id, event_ts_epoch, event_ts_iso, event_type, position, value
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ev["event_id"],
                        ev["lot_id"],
                        ev_epoch,
                        format_iso_utc(ev_epoch),
                        ev["event_type"],
                        int(ev.get("position", 1)),
                        float(ev.get("value", 1.0)),
                    ),
                )
                event_count += 1

            self._recompute_digest_locked(conn)
            conn.commit()
            return {
                "yard_bays": bay_count,
                "timber_lots": lot_count,
                "quarantine_rules": rule_count,
                "telemetry_events": event_count,
            }

    def list_timber_lots(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM timber_lots ORDER BY lot_id").fetchall()
            return [dict(row) for row in rows]

    def list_yard_bays(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM yard_bays ORDER BY bay_id").fetchall()
            return [dict(row) for row in rows]

    def get_yard_bay(self, bay_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM yard_bays WHERE bay_id = ?", (bay_id,)
            ).fetchone()
            return dict(row) if row is not None else None

    def list_quarantine_rules(self, active_only: bool = True) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if active_only:
                rows = conn.execute(
                    "SELECT * FROM quarantine_rules WHERE active = 1 ORDER BY rule_id"
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM quarantine_rules ORDER BY rule_id").fetchall()
            return [dict(row) for row in rows]

    def upsert_quarantine_rule(
        self, rule: dict[str, Any], now_epoch: int | None = None
    ) -> tuple[StateSnapshot, int]:
        start_epoch = parse_iso_utc(rule["effective_start"])
        end_epoch = parse_iso_utc(rule["effective_end"])
        if end_epoch <= start_epoch:
            raise ValueError("effective_end must be strictly greater than effective_start")
        ts_now = int(now_epoch if now_epoch is not None else datetime.now(timezone.utc).timestamp())
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO quarantine_rules (
                    rule_id, version, species_pattern, origin_pattern, cut_form_pattern,
                    action, priority, pest_code, requires_kiln_dried_exemption,
                    effective_start_epoch, effective_end_epoch,
                    effective_start_iso, effective_end_iso, authority, reason, active
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rule["rule_id"],
                    int(rule.get("version", 1)),
                    rule["species_pattern"],
                    rule["origin_pattern"],
                    rule.get("cut_form_pattern", "*"),
                    rule["action"],
                    int(rule["priority"]),
                    rule.get("pest_code", ""),
                    1 if rule.get("requires_kiln_dried_exemption") else 0,
                    start_epoch,
                    end_epoch,
                    format_iso_utc(start_epoch),
                    format_iso_utc(end_epoch),
                    rule.get("authority", ""),
                    rule.get("reason", ""),
                    1 if rule.get("active", True) else 0,
                ),
            )
            cur_rev = int(
                conn.execute(
                    "SELECT meta_val FROM state_meta WHERE meta_key = 'embargo_revision'"
                ).fetchone()[0]
            )
            conn.execute(
                "UPDATE state_meta SET meta_val = ? WHERE meta_key = 'embargo_revision'",
                (str(cur_rev + 1),),
            )
            invalidated = self._invalidate_stale_caches_locked(conn, ts_now)
            snap = self._recompute_digest_locked(conn)
            conn.commit()
            return snap, invalidated

    def set_bay_freeze(
        self,
        bay_id: str,
        frozen: bool,
        reason: str = "",
        updated_at: str | None = None,
        now_epoch: int | None = None,
    ) -> tuple[StateSnapshot, int]:
        ts_now = int(now_epoch if now_epoch is not None else datetime.now(timezone.utc).timestamp())
        updated_iso = updated_at or format_iso_utc(ts_now)
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT revision FROM yard_bays WHERE bay_id = ?", (bay_id,)
            ).fetchone()
            if existing is None:
                raise KeyError(f"Unknown yard bay: {bay_id}")
            new_bay_rev = int(existing["revision"]) + 1
            conn.execute(
                """
                UPDATE yard_bays
                   SET frozen = ?,
                       freeze_reason = ?,
                       updated_at = ?,
                       revision = ?
                 WHERE bay_id = ?
                """,
                (1 if frozen else 0, reason, updated_iso, new_bay_rev, bay_id),
            )
            cur_rev = int(
                conn.execute(
                    "SELECT meta_val FROM state_meta WHERE meta_key = 'yard_revision'"
                ).fetchone()[0]
            )
            conn.execute(
                "UPDATE state_meta SET meta_val = ? WHERE meta_key = 'yard_revision'",
                (str(cur_rev + 1),),
            )
            invalidated = self._invalidate_stale_caches_locked(conn, ts_now)
            snap = self._recompute_digest_locked(conn)
            conn.commit()
            return snap, invalidated

    def add_telemetry_event(self, event: dict[str, Any]) -> None:
        ev_epoch = parse_iso_utc(event["event_ts"])
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO dispatch_telemetry (
                    event_id, lot_id, event_ts_epoch, event_ts_iso, event_type, position, value
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event["event_id"],
                    event["lot_id"],
                    ev_epoch,
                    format_iso_utc(ev_epoch),
                    event["event_type"],
                    int(event.get("position", 1)),
                    float(event.get("value", 1.0)),
                ),
            )
            conn.commit()

    def query_telemetry_pit(self, lot_ids: list[str], cutoff_epoch: int) -> list[dict[str, Any]]:
        if not lot_ids:
            return []
        placeholders = ",".join("?" for _ in lot_ids)
        params: list[Any] = list(lot_ids) + [int(cutoff_epoch)]
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM dispatch_telemetry
                 WHERE lot_id IN ({placeholders})
                   AND event_ts_epoch <= ?
                 ORDER BY event_ts_epoch ASC, event_id ASC
                """,
                params,
            ).fetchall()
            return [dict(row) for row in rows]

    def get_valid_cache(self, query_signature: str, state_digest: str) -> dict[str, Any] | None:
        cache_key = f"{query_signature}:{state_digest}"
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT payload_json, embargo_revision, yard_revision, state_digest
                  FROM recall_cache
                 WHERE cache_key = ?
                   AND status = 'VALID'
                """,
                (cache_key,),
            ).fetchone()
            if row is None:
                return None
            return json.loads(row["payload_json"])

    def put_cache(
        self,
        query_signature: str,
        snapshot: StateSnapshot,
        payload: dict[str, Any],
        now_epoch: int,
    ) -> str:
        cache_key = f"{query_signature}:{snapshot.state_digest}"
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO recall_cache (
                    cache_key, query_signature, state_digest, embargo_revision,
                    yard_revision, payload_json, created_at_epoch, invalidated_at_epoch, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 'VALID')
                """,
                (
                    cache_key,
                    query_signature,
                    snapshot.state_digest,
                    snapshot.embargo_revision,
                    snapshot.yard_revision,
                    json.dumps(payload, ensure_ascii=False, sort_keys=True),
                    int(now_epoch),
                ),
            )
            conn.commit()
        return cache_key

    def cache_stats(self) -> dict[str, int]:
        with self._lock, self._connect() as conn:
            valid = conn.execute(
                "SELECT COUNT(*) FROM recall_cache WHERE status = 'VALID'"
            ).fetchone()[0]
            invalidated = conn.execute(
                "SELECT COUNT(*) FROM recall_cache WHERE status = 'INVALIDATED'"
            ).fetchone()[0]
            return {"valid": int(valid), "invalidated": int(invalidated)}

    def insert_holds(self, holds: list[dict[str, Any]]) -> None:
        """Persist cross-batch allocation hoisting holds (actual bay capacity occupation)."""
        if not holds:
            return
        with self._lock, self._connect() as conn:
            for hold in holds:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO allocation_holds (
                        hold_id, plan_id, query_signature, state_digest, lot_id, bay_id,
                        rank_no, volume_m3, is_split, status, created_at_epoch,
                        expires_at_epoch, revoked_reason, revoked_at_epoch
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', NULL)
                    """,
                    (
                        hold["hold_id"],
                        hold["plan_id"],
                        hold["query_signature"],
                        hold["state_digest"],
                        hold["lot_id"],
                        hold["bay_id"],
                        int(hold["rank_no"]),
                        float(hold["volume_m3"]),
                        1 if hold.get("is_split") else 0,
                        str(hold.get("status", "HELD")),
                        int(hold["created_at_epoch"]),
                        int(hold["expires_at_epoch"]),
                    ),
                )
            conn.commit()

    def list_holds(
        self,
        status: str | None = None,
        query_signature: str | None = None,
        state_digest: str | None = None,
        bay_id: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        if query_signature is not None:
            clauses.append("query_signature = ?")
            params.append(query_signature)
        if state_digest is not None:
            clauses.append("state_digest = ?")
            params.append(state_digest)
        if bay_id is not None:
            clauses.append("bay_id = ?")
            params.append(bay_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM allocation_holds {where} ORDER BY created_at_epoch, hold_id",
                params,
            ).fetchall()
            return [dict(row) for row in rows]

    def active_holds(
        self,
        now_epoch: int,
        query_signature: str | None = None,
        state_digest: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return HELD holds occupying at ``now_epoch``: created <= now < expires (half-open)."""
        return [
            hold
            for hold in self.list_holds(
                status="HELD",
                query_signature=query_signature,
                state_digest=state_digest,
            )
            if int(hold["created_at_epoch"]) <= int(now_epoch) < int(hold["expires_at_epoch"])
        ]

    def bay_hold_volume_map(self, now_epoch: int) -> dict[str, float]:
        """Sum actually-occupied hoisting volume per bay across all unexpired HELD holds."""
        occupancy: dict[str, float] = {}
        for hold in self.active_holds(now_epoch=now_epoch):
            bay_id = str(hold["bay_id"])
            occupancy[bay_id] = occupancy.get(bay_id, 0.0) + float(hold["volume_m3"])
        return occupancy

    def revoke_holds(self, hold_ids: list[str], reason: str, now_epoch: int) -> int:
        """Mark holds as revoked; revoked occupation is never silently restored."""
        if not hold_ids:
            return 0
        placeholders = ",".join("?" for _ in hold_ids)
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                f"""
                UPDATE allocation_holds
                   SET status = 'REVOKED',
                       revoked_reason = ?,
                       revoked_at_epoch = ?
                 WHERE hold_id IN ({placeholders})
                   AND status = 'HELD'
                """,
                [reason, int(now_epoch), *hold_ids],
            )
            conn.commit()
            return cur.rowcount

    def sweep_expired_holds(self, now_epoch: int) -> int:
        """Lazily transition HELD holds past their loading window to EXPIRED."""
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE allocation_holds
                   SET status = 'EXPIRED',
                       revoked_reason = 'LOADING_WINDOW_ELAPSED',
                       revoked_at_epoch = ?
                 WHERE status = 'HELD'
                   AND expires_at_epoch <= ?
                """,
                (int(now_epoch), int(now_epoch)),
            )
            conn.commit()
            return cur.rowcount

    def save_audit_voucher(self, voucher: dict[str, Any]) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO audit_vouchers (
                    voucher_id, query_id, query_ts_iso, state_digest, status_code,
                    result_count, blocked_count, voucher_json, created_at_iso
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    voucher["voucher_id"],
                    voucher["query_id"],
                    voucher["query_ts_iso"],
                    voucher["state_digest"],
                    voucher["status_code"],
                    int(voucher["result_count"]),
                    int(voucher["blocked_count"]),
                    json.dumps(voucher, ensure_ascii=False, sort_keys=True),
                    voucher["created_at_iso"],
                ),
            )
            conn.commit()

    def list_audit_vouchers(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT voucher_json FROM audit_vouchers
                 ORDER BY created_at_iso DESC, voucher_id DESC
                 LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
            return [json.loads(row["voucher_json"]) for row in rows]

    def get_audit_voucher(self, voucher_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT voucher_json FROM audit_vouchers WHERE voucher_id = ?",
                (voucher_id,),
            ).fetchone()
            return json.loads(row["voucher_json"]) if row is not None else None
