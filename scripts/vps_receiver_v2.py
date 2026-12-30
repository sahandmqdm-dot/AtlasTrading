"""Atlas VPS Receiver v2: verified Edge SQLite import into canonical Windows Atlas."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from atlas.market_data.database import DEFAULT_MARKET_DATA_DB, AtlasMarketDataDatabase
from atlas.market_data.edge_import import (
    EdgeImportError,
    import_edge_sqlite_batch,
    import_instrument_catalog_batch,
)

BIND = os.environ.get("ATLAS_RECEIVER_BIND", "127.0.0.1")
ALLOWED_PEER = os.environ.get("ATLAS_ALLOWED_PEER", "127.0.0.1")
PORT = int(os.environ.get("ATLAS_RECEIVER_PORT", "8790"))
MAX_BYTES = 512 * 1024 * 1024
BATCH_RE = re.compile(r"^[A-Za-z0-9._-]{8,100}$")
HASH_RE = re.compile(r"^[a-fA-F0-9]{64}$")
DATABASE_PATH = Path(os.environ.get("ATLAS_MARKET_DATA_DB", str(DEFAULT_MARKET_DATA_DB))).resolve()
STAGING = ROOT / "incoming" / "vps_v2"


class ReceiverHandler(BaseHTTPRequestHandler):
    server_version = "AtlasVPSReceiver/2.1"

    def log_message(self, fmt, *args):
        try:
            print("%s - %s" % (self.client_address[0], fmt % args), flush=True)
        except (BrokenPipeError, OSError, ValueError):
            # Logging must never prevent an HTTP response from being sent.
            pass

    def reply(self, status: int, payload: dict):
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != "/health":
            return self.reply(404, {"ok": False, "error": "not_found"})
        return self.reply(
            200,
            {
                "ok": True,
                "service": "atlas-vps-inbox",
                "version": 2,
                "mode": "transactional_import",
                "database": str(DATABASE_PATH),
            },
        )

    def do_POST(self):
        if self.client_address[0] != ALLOWED_PEER:
            return self.reply(403, {"ok": False, "error": "peer_not_allowed"})
        if self.path not in {"/v2/events", "/v2/instruments"}:
            return self.reply(404, {"ok": False, "error": "not_found"})

        batch_id = self.headers.get("X-Batch-ID", "")
        expected_sha = self.headers.get("X-Content-SHA256", "")
        if not BATCH_RE.fullmatch(batch_id) or not HASH_RE.fullmatch(expected_sha):
            return self.reply(400, {"ok": False, "error": "invalid_batch_or_hash"})
        try:
            byte_count = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self.reply(411, {"ok": False, "error": "content_length_required"})
        if byte_count < 100 or byte_count > MAX_BYTES:
            return self.reply(413, {"ok": False, "error": "payload_size_rejected"})

        STAGING.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=batch_id + ".", suffix=".upload.part", dir=STAGING)
        received = 0
        digest = hashlib.sha256()
        try:
            with os.fdopen(fd, "wb") as target:
                while received < byte_count:
                    chunk = self.rfile.read1(min(64 * 1024, byte_count - received))
                    if not chunk:
                        raise ValueError("truncated_upload")
                    target.write(chunk)
                    digest.update(chunk)
                    received += len(chunk)
                target.flush()
                os.fsync(target.fileno())

            if digest.hexdigest().lower() != expected_sha.lower():
                raise ValueError("sha256_mismatch")

            store = AtlasMarketDataDatabase(DATABASE_PATH)
            if self.path == "/v2/events":
                receipt = import_edge_sqlite_batch(
                    temp_name,
                    batch_id=batch_id,
                    source_node="vps-edge",
                    expected_sha256=expected_sha,
                    expected_byte_count=byte_count,
                    store=store,
                )
            else:
                receipt = import_instrument_catalog_batch(
                    temp_name,
                    batch_id=batch_id,
                    source_node="vps-edge",
                    expected_sha256=expected_sha,
                    expected_byte_count=byte_count,
                    store=store,
                )
            # The durable receipt is already committed. A lost HTTP response is
            # recoverable by replaying the same batch ID and exact content hash.
            os.unlink(temp_name)
            return self.reply(
                200,
                {
                    "ok": True,
                    "status": "IMPORTED",
                    "batch_id": receipt["batch_id"],
                    "sha256": receipt["sha256"],
                    "byte_count": receipt["byte_count"],
                    **(
                        {"imported_event_count": receipt["imported_event_count"]}
                        if "imported_event_count" in receipt
                        else {
                            "imported_instrument_count": receipt["imported_instrument_count"],
                            "venue_counts": receipt.get("venue_counts", {}),
                        }
                    ),
                    "readback_hash": receipt["readback_hash"],
                    "acknowledged_at": receipt["acknowledged_at"],
                },
            )
        except (ValueError, OSError, EdgeImportError) as exc:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            return self.reply(422, {"ok": False, "error": str(exc)})
        except Exception as exc:
            # Fail closed; source VPS spool is never acknowledged.
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            print("IMPORT_ERROR %s: %s" % (type(exc).__name__, exc), flush=True)
            return self.reply(500, {"ok": False, "error": "import_failed"})


class ReceiverServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 16


if __name__ == "__main__":
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STAGING.mkdir(parents=True, exist_ok=True)
    # Bootstrap schema before accepting uploads; no collector is started here.
    AtlasMarketDataDatabase(DATABASE_PATH)
    print(
        f"Listening on {BIND}:{PORT}; peer={ALLOWED_PEER}; "
        f"database={DATABASE_PATH}; mode=transactional_import",
        flush=True,
    )
    ReceiverServer((BIND, PORT), ReceiverHandler).serve_forever()
