"""Pure-stdlib ThreadingHTTPServer API server and in-process request dispatcher."""

from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from typing import Any
from urllib.parse import parse_qs, urlparse

from timber_lot_recall.cli import TimberRecallEngine, default_db_path
from timber_lot_recall.core.yard_vault import default_policy_path, default_sample_dir

ROUTE_TABLE: list[dict[str, str]] = [
    {"method": "GET", "path": "/healthz", "summary": "Liveness and SQLite WAL vault status"},
    {"method": "GET", "path": "/routes", "summary": "Registered HTTP API endpoints"},
    {"method": "GET", "path": "/api/state", "summary": "Current embargo/yard revision and cache stats"},
    {"method": "GET", "path": "/api/bays", "summary": "List yard storage bays and freeze states"},
    {"method": "GET", "path": "/api/embargoes", "summary": "List active forestry quarantine rules"},
    {"method": "POST", "path": "/api/recall", "summary": "Run multi-channel recall and quarantine release"},
    {"method": "POST", "path": "/api/embargoes", "summary": "Issue/update embargo rule and invalidate cache"},
    {"method": "POST", "path": "/api/bays/freeze", "summary": "Freeze/unfreeze yard bay and invalidate cache"},
    {"method": "GET", "path": "/api/audit/vouchers", "summary": "List recent persisted release audit vouchers"},
    {"method": "GET", "path": "/api/audit/vouchers/{id}", "summary": "Fetch a specific release audit voucher"},
    {"method": "GET", "path": "/api/holds", "summary": "List active hoisting holds and per-bay occupation"},
    {"method": "POST", "path": "/api/demo", "summary": "Execute end-to-end demo workflow"},
    {"method": "POST", "path": "/api/degraded", "summary": "Execute degraded/dirty sourcing scenarios"},
]


def dispatch_request(
    engine: TimberRecallEngine,
    method: str,
    raw_path: str,
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Pure-Python HTTP route dispatcher shared by ThreadingHTTPServer and unit tests."""
    parsed_url = urlparse(raw_path)
    path = parsed_url.path.rstrip("/") or "/"
    query_params = parse_qs(parsed_url.query)
    verb = method.upper()
    payload = body or {}

    try:
        if verb == "GET" and path == "/healthz":
            snap = engine.vault.get_state_snapshot()
            return int(HTTPStatus.OK), {
                "status": "ok",
                "service": "timber_lot_recall",
                "embargo_revision": snap.embargo_revision,
                "yard_revision": snap.yard_revision,
                "state_digest": snap.state_digest,
                "lot_count": len(engine.vault.list_timber_lots()),
            }

        if verb == "GET" and path == "/routes":
            return int(HTTPStatus.OK), {"service": "timber_lot_recall", "routes": ROUTE_TABLE}

        if verb == "GET" and path == "/api/state":
            snap = engine.vault.get_state_snapshot()
            return int(HTTPStatus.OK), {
                "embargo_revision": snap.embargo_revision,
                "yard_revision": snap.yard_revision,
                "state_digest": snap.state_digest,
                "cache_stats": engine.vault.cache_stats(),
            }

        if verb == "GET" and path == "/api/bays":
            bays = [bay.to_dict() for bay in engine.dispatch.load_bays().values()]
            return int(HTTPStatus.OK), {"count": len(bays), "bays": bays}

        if verb == "GET" and path == "/api/embargoes":
            rules = [rule.to_dict() for rule in engine.quarantine.load_rules(active_only=True)]
            return int(HTTPStatus.OK), {"count": len(rules), "rules": rules}

        if verb == "POST" and path == "/api/recall":
            raw_query = str(payload.get("query", ""))
            query_ts = payload.get("query_ts", "2026-11-15T10:00:00Z")
            top_k = int(payload.get("top_k", 5))
            ground_truth = payload.get("ground_truth_lot_ids") or []
            use_cache = bool(payload.get("use_cache", True))
            result = engine.execute_recall(
                raw_query=raw_query,
                query_ts=query_ts,
                top_k=top_k,
                ground_truth_lot_ids=list(ground_truth),
                use_cache=use_cache,
            )
            return int(HTTPStatus.OK), result

        if verb == "POST" and path == "/api/embargoes":
            required = ("rule_id", "species_pattern", "origin_pattern", "action", "priority", "effective_start", "effective_end")
            missing = [k for k in required if k not in payload]
            if missing:
                return int(HTTPStatus.BAD_REQUEST), {
                    "error": "missing_fields",
                    "missing": missing,
                }
            res = engine.issue_embargo(payload)
            return int(HTTPStatus.OK), res

        if verb == "POST" and path == "/api/bays/freeze":
            if "bay_id" not in payload:
                return int(HTTPStatus.BAD_REQUEST), {"error": "missing_bay_id"}
            res = engine.freeze_bay(
                bay_id=str(payload["bay_id"]),
                reason=str(payload.get("reason", "API freeze update")),
                frozen=bool(payload.get("frozen", True)),
            )
            return int(HTTPStatus.OK), res

        if verb == "GET" and path == "/api/audit/vouchers":
            limit = int(query_params.get("limit", ["20"])[0])
            vouchers = engine.audit.list_recent_vouchers(limit=max(1, min(limit, 100)))
            return int(HTTPStatus.OK), {"count": len(vouchers), "vouchers": vouchers}

        if verb == "GET" and path.startswith("/api/audit/vouchers/"):
            voucher_id = path.split("/api/audit/vouchers/", 1)[1]
            voucher = engine.audit.get_voucher(voucher_id)
            if voucher is None:
                return int(HTTPStatus.NOT_FOUND), {"error": "voucher_not_found", "voucher_id": voucher_id}
            return int(HTTPStatus.OK), {"voucher": voucher}

        if verb == "GET" and path == "/api/holds":
            now_ts = query_params.get("now_ts", [None])[0]
            return int(HTTPStatus.OK), engine.list_hold_ledger(now_ts=now_ts)

        if verb == "POST" and path == "/api/demo":
            return int(HTTPStatus.OK), engine.run_demo()

        if verb == "POST" and path == "/api/degraded":
            return int(HTTPStatus.OK), engine.run_degraded_scenarios()

        return int(HTTPStatus.NOT_FOUND), {"error": "route_not_found", "method": verb, "path": path}

    except KeyError as exc:
        return int(HTTPStatus.NOT_FOUND), {"error": "not_found", "detail": str(exc)}
    except ValueError as exc:
        return int(HTTPStatus.BAD_REQUEST), {"error": "invalid_request", "detail": str(exc)}


def create_server(
    engine: TimberRecallEngine,
    host: str = "0.0.0.0",
    port: int = 8000,
) -> ThreadingHTTPServer:
    class TimberHTTPHandler(BaseHTTPRequestHandler):
        def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            if not raw:
                return {}
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:
            status, payload = dispatch_request(engine, "GET", self.path)
            self._send_json(status, payload)

        def do_POST(self) -> None:
            try:
                body = self._read_json_body()
            except json.JSONDecodeError as exc:
                self._send_json(int(HTTPStatus.BAD_REQUEST), {"error": "invalid_json", "detail": str(exc)})
                return
            status, payload = dispatch_request(engine, "POST", self.path, body=body)
            self._send_json(status, payload)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    return ThreadingHTTPServer((host, int(port)), TimberHTTPHandler)


def main() -> None:
    host = os.environ.get("TIMBER_HOST", "0.0.0.0")
    port = int(os.environ.get("TIMBER_PORT", "8000"))
    engine = TimberRecallEngine(
        db_path=default_db_path(),
        policy_path=default_policy_path(),
        sample_dir=default_sample_dir(),
        auto_seed=True,
    )
    server = create_server(engine=engine, host=host, port=port)
    print(f"timber_lot_recall listening on http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
