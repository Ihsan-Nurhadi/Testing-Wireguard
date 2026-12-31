#!/usr/bin/env python3
"""Lightweight live monitoring dashboard server for wg-easy v15.

Polls only the wg-easy API (URL + username + password) and serves a real-time
web dashboard with charts (online peers, RX/TX throughput, API latency, top clients).
Uses only Python standard library.
"""

import collections
import csv
import datetime
import io
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

# Allow importing WgEasyClient from same directory
SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

from wg_easy_sync import WgEasyClient  # noqa: E402

DASHBOARD_HTML = PROJECT_ROOT / "dashboard" / "index.html"
MAX_HISTORY = int(os.environ.get("DASHBOARD_MAX_HISTORY", "120"))


def get_display_tz() -> datetime.timezone:
    """Return configured timezone offset (defaults to UTC+7 / WIB)."""
    try:
        offset_hours = float(os.environ.get("DASHBOARD_TZ_OFFSET_HOURS", "7"))
    except ValueError:
        offset_hours = 7.0
    return datetime.timezone(datetime.timedelta(hours=offset_hours))


def fmt_local_time(ts: float | None = None, fmt: str = "%H:%M:%S") -> str:
    dt = datetime.datetime.fromtimestamp(ts if ts is not None else time.time(), tz=get_display_tz())
    return dt.strftime(fmt)


def load_dotenv(env_path: Path) -> None:
    """Minimal .env loader (does not overwrite already-set env vars)."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def parse_timestamp_sec(value: Any) -> float | None:
    """Parse ISO8601 timestamp or unix epoch (sec/ms) returned by wg-easy."""
    if value is None or value == "" or value == 0:
        return None
    if isinstance(value, (int, float)):
        # If milliseconds, convert to seconds
        return value / 1000.0 if value > 1e11 else float(value)
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            num = float(s)
            return num / 1000.0 if num > 1e11 else num
        except ValueError:
            pass
        try:
            dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
            return dt.timestamp()
        except ValueError:
            return None
    return None


def pick_number(d: dict, *keys: str) -> int:
    for k in keys:
        if k in d and d[k] is not None:
            try:
                return int(d[k])
            except (ValueError, TypeError):
                pass
    return 0


class MonitorState:
    def __init__(self, base_url: str, username: str, password: str, prefix: str, poll_interval: float):
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.prefix = prefix
        self.poll_interval = max(1.0, poll_interval)
        self.lock = threading.Lock()
        self.client: WgEasyClient | None = None
        self.history: collections.deque[dict[str, Any]] = collections.deque(maxlen=MAX_HISTORY)
        self.prev_rx: int | None = None
        self.prev_tx: int | None = None
        self.prev_ts: float | None = None
        self.snapshot: dict[str, Any] = {
            "status": "connecting",
            "error": None,
            "target_url": self.base_url,
            "poll_interval": self.poll_interval,
            "prefix": self.prefix,
            "updated_at": None,
            "updated_ts": None,
            "summary": {
                "total": 0,
                "online": 0,
                "offline": 0,
                "enabled": 0,
                "disabled": 0,
                "dummy_total": 0,
                "dummy_online": 0,
                "total_rx": 0,
                "total_tx": 0,
                "rx_rate_bps": 0.0,
                "tx_rate_bps": 0.0,
                "latency_ms": 0.0,
            },
            "clients": [],
            "history": [],
        }

    def _ensure_login(self) -> WgEasyClient:
        if self.client is None:
            c = WgEasyClient(self.base_url, self.username, self.password, timeout=10)
            c.login()
            self.client = c
        return self.client

    def poll_once(self) -> None:
        now = time.time()
        ts_label = fmt_local_time(now, "%H:%M:%S")
        t0 = time.perf_counter()
        try:
            api = self._ensure_login()
            try:
                raw_clients = api.list_clients()
            except RuntimeError as e:
                # Re-login once on auth/session expiry
                if "401" in str(e) or "403" in str(e):
                    self.client = None
                    api = self._ensure_login()
                    raw_clients = api.list_clients()
                else:
                    raise

            latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)

            total = len(raw_clients)
            online = 0
            enabled = 0
            disabled = 0
            dummy_total = 0
            dummy_online = 0
            total_rx = 0
            total_tx = 0
            clients_clean = []

            for item in raw_clients:
                name = str(item.get("name", ""))
                is_enabled = bool(item.get("enabled", True))
                if is_enabled:
                    enabled += 1
                else:
                    disabled += 1

                rx = pick_number(item, "transferRx", "transfer_rx", "rx")
                tx = pick_number(item, "transferTx", "transfer_tx", "tx")
                total_rx += rx
                total_tx += tx

                hs_ts = parse_timestamp_sec(
                    item.get("latestHandshakeAt")
                    or item.get("latest_handshake_at")
                    or item.get("latestHandshake")
                )
                hs_age = round(now - hs_ts, 0) if hs_ts and hs_ts > 0 else None
                is_online = bool(hs_age is not None and 0 <= hs_age <= 180 and is_enabled)
                if is_online:
                    online += 1

                is_dummy = name.startswith(self.prefix)
                if is_dummy:
                    dummy_total += 1
                    if is_online:
                        dummy_online += 1

                ipv4 = (
                    item.get("ipv4Address")
                    or item.get("address")
                    or item.get("ip")
                    or ""
                )

                clients_clean.append(
                    {
                        "id": str(item.get("id", "")),
                        "name": name,
                        "ip": str(ipv4),
                        "enabled": is_enabled,
                        "online": is_online,
                        "is_dummy": is_dummy,
                        "handshake_age_s": int(hs_age) if hs_age is not None else None,
                        "rx": rx,
                        "tx": tx,
                        "total_bytes": rx + tx,
                    }
                )

            # Calculate RX/TX rate (bytes/sec) from deltas
            rx_rate = 0.0
            tx_rate = 0.0
            if self.prev_ts is not None and self.prev_rx is not None and self.prev_tx is not None:
                dt = now - self.prev_ts
                if dt > 0:
                    rx_rate = max(0.0, (total_rx - self.prev_rx) / dt)
                    tx_rate = max(0.0, (total_tx - self.prev_tx) / dt)

            self.prev_rx = total_rx
            self.prev_tx = total_tx
            self.prev_ts = now

            offline = max(0, enabled - online)
            point = {
                "t": ts_label,
                "ts": round(now, 1),
                "online": online,
                "total": total,
                "dummy_online": dummy_online,
                "rx_rate_kbps": round(rx_rate / 1024.0, 2),
                "tx_rate_kbps": round(tx_rate / 1024.0, 2),
                "latency_ms": latency_ms,
                "ok": True,
            }

            with self.lock:
                self.history.append(point)
                self.snapshot = {
                    "status": "ok",
                    "error": None,
                    "target_url": self.base_url,
                    "poll_interval": self.poll_interval,
                    "prefix": self.prefix,
                    "updated_at": ts_label,
                    "updated_ts": round(now, 1),
                    "summary": {
                        "total": total,
                        "online": online,
                        "offline": offline,
                        "enabled": enabled,
                        "disabled": disabled,
                        "dummy_total": dummy_total,
                        "dummy_online": dummy_online,
                        "total_rx": total_rx,
                        "total_tx": total_tx,
                        "rx_rate_bps": round(rx_rate, 1),
                        "tx_rate_bps": round(tx_rate, 1),
                        "latency_ms": latency_ms,
                    },
                    "clients": clients_clean,
                    "history": list(self.history),
                }
        except Exception as exc:
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            self.client = None
            point = {
                "t": ts_label,
                "ts": round(now, 1),
                "online": 0,
                "total": self.snapshot["summary"]["total"],
                "dummy_online": 0,
                "rx_rate_kbps": 0.0,
                "tx_rate_kbps": 0.0,
                "latency_ms": latency_ms,
                "ok": False,
            }
            with self.lock:
                self.history.append(point)
                self.snapshot["status"] = "error"
                self.snapshot["error"] = str(exc)
                self.snapshot["updated_at"] = ts_label
                self.snapshot["updated_ts"] = round(now, 1)
                self.snapshot["summary"]["latency_ms"] = latency_ms
                self.snapshot["history"] = list(self.history)

    def run_forever(self) -> None:
        while True:
            self.poll_once()
            time.sleep(self.poll_interval)


def make_handler(state: MonitorState):
    class DashboardHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            # Suppress noisy per-poll access logs
            pass

        def _send_json(self, payload: dict[str, Any], code: int = 200) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_download(self, raw: bytes, content_type: str, filename: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                if not DASHBOARD_HTML.exists():
                    self._send_json({"error": "dashboard/index.html not found"}, 404)
                    return
                body = DASHBOARD_HTML.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if path == "/api/stats":
                with state.lock:
                    payload = dict(state.snapshot)
                self._send_json(payload)
                return

            if path == "/api/export/clients.csv":
                stamp = fmt_local_time(fmt="%Y%m%d-%H%M%S")
                buf = io.StringIO()
                writer = csv.writer(buf)
                writer.writerow([
                    "id", "name", "ip", "status", "enabled", "is_dummy",
                    "handshake_age_s", "rx_bytes", "tx_bytes", "total_bytes",
                    "rx_mb", "tx_mb", "total_mb",
                ])
                with state.lock:
                    clients = list(state.snapshot.get("clients", []))
                for c in clients:
                    st = "disabled" if not c.get("enabled") else ("online" if c.get("online") else "offline")
                    rx = c.get("rx", 0)
                    tx = c.get("tx", 0)
                    tot = c.get("total_bytes", rx + tx)
                    writer.writerow([
                        c.get("id", ""), c.get("name", ""), c.get("ip", ""),
                        st, c.get("enabled", True), c.get("is_dummy", False),
                        c.get("handshake_age_s", ""),
                        rx, tx, tot,
                        f"{rx / 1048576:.2f}", f"{tx / 1048576:.2f}", f"{tot / 1048576:.2f}",
                    ])
                self._send_download(
                    buf.getvalue().encode("utf-8-sig"),
                    "text/csv; charset=utf-8",
                    f"wg-clients-{stamp}.csv",
                )
                return

            if path == "/api/export/history.csv":
                stamp = fmt_local_time(fmt="%Y%m%d-%H%M%S")
                buf = io.StringIO()
                writer = csv.writer(buf)
                writer.writerow([
                    "time", "timestamp", "online", "total", "dummy_online",
                    "rx_rate_kbps", "tx_rate_kbps", "latency_ms", "ok",
                ])
                with state.lock:
                    history = list(state.snapshot.get("history", []))
                for p in history:
                    writer.writerow([
                        p.get("t", ""), p.get("ts", ""),
                        p.get("online", 0), p.get("total", 0), p.get("dummy_online", 0),
                        p.get("rx_rate_kbps", 0), p.get("tx_rate_kbps", 0),
                        p.get("latency_ms", 0), p.get("ok", True),
                    ])
                self._send_download(
                    buf.getvalue().encode("utf-8-sig"),
                    "text/csv; charset=utf-8",
                    f"wg-history-{stamp}.csv",
                )
                return

            if path == "/api/export/snapshot.json":
                stamp = fmt_local_time(fmt="%Y%m%d-%H%M%S")
                with state.lock:
                    payload = dict(state.snapshot)
                raw = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
                self._send_download(
                    raw,
                    "application/json; charset=utf-8",
                    f"wg-snapshot-{stamp}.json",
                )
                return

            if path == "/api/health":
                self._send_json({"ok": True, "status": state.snapshot["status"]})
                return

            self._send_json({"error": "not found"}, 404)

    return DashboardHandler


def main() -> None:
    load_dotenv(PROJECT_ROOT / ".env")

    base_url = os.environ.get("WG_EASY_URL", "").strip()
    username = os.environ.get("WG_EASY_USERNAME", "").strip()
    password = os.environ.get("WG_EASY_PASSWORD", "").strip()
    prefix = os.environ.get("WG_EASY_CLIENT_PREFIX", "dummy-").strip() or "dummy-"
    poll_interval = float(os.environ.get("DASHBOARD_POLL_INTERVAL", "3"))
    bind_host = os.environ.get("DASHBOARD_HOST", "0.0.0.0")
    port = int(os.environ.get("DASHBOARD_PORT", "3021"))

    if not base_url or not username or not password or password == "GANTI_DENGAN_PASSWORD_WG_EASY":
        print(
            "[dashboard] ERROR: Isi WG_EASY_URL, WG_EASY_USERNAME, dan WG_EASY_PASSWORD di file .env terlebih dahulu!",
            file=sys.stderr,
        )
        sys.exit(1)

    state = MonitorState(base_url, username, password, prefix, poll_interval)
    poller = threading.Thread(target=state.run_forever, daemon=True)
    poller.start()

    server = ThreadingHTTPServer((bind_host, port), make_handler(state))
    print("==========================================================")
    print(" WireGuard Live Monitoring Dashboard")
    print(f" Target API : {base_url}")
    print(f" Interval   : {poll_interval}s")
    print(f" Buka UI di : http://localhost:{port}")
    print("==========================================================")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[dashboard] Dihentikan.")
        server.server_close()


if __name__ == "__main__":
    main()
