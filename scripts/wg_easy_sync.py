#!/usr/bin/env python3
"""Auto-sync (create/download/delete) dummy WireGuard clients via wg-easy v15 API.

Uses only Python standard library (urllib + http.cookiejar).
"""

import base64
import http.cookiejar
import json
import os
import re
import stat
import sys
import urllib.error
import urllib.request
from pathlib import Path

OUTPUT_DIR = Path(os.environ.get("OUTPUT_DIR", "/app/output"))
CLIENTS_JSON = OUTPUT_DIR / "clients.json"
CLIENT_CONFS_DIR = OUTPUT_DIR / "client_configs"


class WgEasyClient:
    def __init__(self, base_url: str, username: str, password: str, timeout: int = 30):
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.timeout = timeout
        self.cookie_jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookie_jar)
        )
        self.use_basic_auth = False

    def _build_headers(self, extra: dict | None = None) -> dict:
        headers = {"Accept": "application/json, text/plain, */*"}
        if self.use_basic_auth and self.username and self.password:
            token = base64.b64encode(
                f"{self.username}:{self.password}".encode("utf-8")
            ).decode("ascii")
            headers["Authorization"] = f"Basic {token}"
        if extra:
            headers.update(extra)
        return headers

    def request(
        self,
        method: str,
        path: str,
        json_body: dict | None = None,
        allow_error: bool = False,
    ) -> tuple[int, str]:
        url = f"{self.base_url}{path}"
        data = None
        extra_headers: dict[str, str] = {}
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            extra_headers["Content-Type"] = "application/json"

        req = urllib.request.Request(
            url,
            data=data,
            headers=self._build_headers(extra_headers),
            method=method,
        )
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                return resp.status, resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")
            if allow_error:
                return e.code, body
            raise RuntimeError(f"HTTP {e.code} {method} {path}: {body[:300]}") from e

    def login(self) -> None:
        # 1) Coba session login (wg-easy v15: username + password)
        status, body = self.request(
            "POST",
            "/api/session",
            {"username": self.username, "password": self.password, "remember": True},
            allow_error=True,
        )
        if 200 <= status < 300:
            if "TOTP_REQUIRED" in body:
                raise RuntimeError(
                    "Akun wg-easy memakai 2FA/TOTP. Nonaktifkan 2FA sementara untuk akun API ini."
                )
            print("[wg-easy] Login via /api/session berhasil.")
            return

        # 2) Fallback: HTTP Basic Auth (didukung wg-easy v15)
        self.use_basic_auth = True
        status, body = self.request("GET", "/api/client", allow_error=True)
        if 200 <= status < 300:
            print("[wg-easy] Autentikasi via HTTP Basic Auth berhasil.")
            return

        raise RuntimeError(
            f"Gagal login ke wg-easy ({self.base_url}). "
            f"Periksa WG_EASY_USERNAME / WG_EASY_PASSWORD (dan pastikan 2FA nonaktif). "
            f"Status terakhir: HTTP {status} {body[:200]}"
        )

    def list_clients(self) -> list[dict]:
        _, body = self.request("GET", "/api/client")
        data = json.loads(body)
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and isinstance(data.get("clients"), list):
            return data["clients"]
        raise RuntimeError(f"Format response GET /api/client tidak dikenal: {body[:200]}")

    def create_client(self, name: str) -> dict | None:
        _, body = self.request(
            "POST",
            "/api/client",
            {"name": name, "expiresAt": None},
        )
        try:
            return json.loads(body) if body.strip() else None
        except json.JSONDecodeError:
            return None

    def get_configuration(self, client_id: str) -> str:
        _, body = self.request("GET", f"/api/client/{client_id}/configuration")
        return body

    def delete_client(self, client_id: str) -> None:
        self.request("DELETE", f"/api/client/{client_id}")


def parse_wg_conf(conf_text: str) -> dict:
    """Parse WireGuard .conf into a flat dict."""
    section = ""
    result: dict[str, str] = {}
    for raw_line in conf_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip().lower()
            continue
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip().lower()
        val = val.strip()
        if section == "interface":
            result[f"iface_{key}"] = val
        elif section == "peer":
            result[f"peer_{key}"] = val
    return result


def extract_ipv4(address_field: str) -> str:
    """Pick IPv4 address without CIDR mask from Address = 10.8.0.10/32, fdcc::/128."""
    for part in address_field.split(","):
        candidate = part.strip().split("/")[0].strip()
        if re.match(r"^\d+\.\d+\.\d+\.\d+$", candidate):
            return candidate
    raise ValueError(f"Tidak menemukan IPv4 di Address='{address_field}'")


def split_endpoint(endpoint: str) -> tuple[str, int]:
    endpoint = endpoint.strip()
    if endpoint.startswith("[") and "]:" in endpoint:
        host, port_str = endpoint[1:].split("]:", 1)
        return host, int(port_str)
    if ":" in endpoint:
        host, port_str = endpoint.rsplit(":", 1)
        return host, int(port_str)
    return endpoint, 51820


def cmd_sync(client: WgEasyClient, force: bool) -> None:
    if CLIENTS_JSON.exists() and not force:
        print(
            f"[wg-easy] {CLIENTS_JSON} sudah ada. Lewati sync (set FORCE_SYNC=true atau --force untuk sync ulang)."
        )
        return

    peer_count = int(os.environ.get("PEER_COUNT", "200"))
    prefix = os.environ.get("WG_EASY_CLIENT_PREFIX", "dummy-").strip() or "dummy-"
    export_confs = os.environ.get("EXPORT_CLIENT_CONFS", "false").lower() == "true"
    override_host = os.environ.get("WG_ENDPOINT_HOST", "").strip()
    override_port = os.environ.get("WG_ENDPOINT_PORT", "").strip()
    override_allowed = os.environ.get("WG_ALLOWED_IPS", "").strip()
    keepalive = int(os.environ.get("WG_KEEPALIVE", "25"))
    width = max(3, len(str(peer_count)))

    existing = client.list_clients()
    by_name = {c.get("name"): c for c in existing if c.get("name")}

    target_names = [f"{prefix}{i:0{width}d}" for i in range(1, peer_count + 1)]
    to_create = [name for name in target_names if name not in by_name]

    if to_create:
        print(f"[wg-easy] Membuat {len(to_create)} client baru di wg-easy...")
        for idx, name in enumerate(to_create, 1):
            client.create_client(name)
            if idx % 25 == 0 or idx == len(to_create):
                print(f"  - Created {idx}/{len(to_create)}")
        existing = client.list_clients()
        by_name = {c.get("name"): c for c in existing if c.get("name")}
    else:
        print(f"[wg-easy] Semua {len(target_names)} client '{prefix}*' sudah ada di wg-easy.")

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    if export_confs:
        CLIENT_CONFS_DIR.mkdir(parents=True, exist_ok=True)

    print(f"[wg-easy] Mengunduh konfigurasi untuk {peer_count} client...")
    clients_out = []
    server_pubkey = ""
    endpoint_host = override_host
    endpoint_port = int(override_port) if override_port else 0
    allowed_ips = override_allowed or "10.8.0.0/24"

    for i, name in enumerate(target_names, 1):
        meta = by_name.get(name)
        if not meta:
            raise RuntimeError(f"Client '{name}' tidak ditemukan setelah dibuat.")
        cid = str(meta.get("id"))
        conf_text = client.get_configuration(cid)
        parsed = parse_wg_conf(conf_text)

        priv = parsed.get("iface_privatekey", "")
        addr = parsed.get("iface_address", "")
        pub_srv = parsed.get("peer_publickey", "")
        psk = parsed.get("peer_presharedkey", "")
        ep = parsed.get("peer_endpoint", "")
        ka = int(parsed.get("peer_persistentkeepalive", str(keepalive)))

        if not priv or not addr:
            raise RuntimeError(f"Config client '{name}' tidak lengkap:\n{conf_text}")

        ip_str = extract_ipv4(addr)
        if pub_srv and not server_pubkey:
            server_pubkey = pub_srv
        if ep:
            ep_h, ep_p = split_endpoint(ep)
            if not endpoint_host:
                endpoint_host = ep_h
            if not endpoint_port:
                endpoint_port = ep_p

        clients_out.append(
            {
                "id": i,
                "wg_easy_id": cid,
                "name": name,
                "netns": f"c-{i:0{width}d}",
                "iface": f"wg-{i:0{width}d}",
                "ip": ip_str,
                "private_key": priv,
                "preshared_key": psk,
                "public_key": meta.get("publicKey", ""),
            }
        )

        if export_confs:
            (CLIENT_CONFS_DIR / f"{name}.conf").write_text(conf_text, encoding="utf-8")

        if i % 50 == 0 or i == peer_count:
            print(f"  - Downloaded {i}/{peer_count}")

    if not endpoint_port:
        endpoint_port = 51820

    CLIENTS_JSON.write_text(
        json.dumps(
            {
                "source": "wg-easy",
                "endpoint_host": endpoint_host,
                "endpoint_port": endpoint_port,
                "server_public_key": server_pubkey,
                "server_tunnel_ip": os.environ.get("WG_SERVER_TUNNEL_IP", "10.8.0.1"),
                "allowed_ips": allowed_ips,
                "keepalive": keepalive,
                "clients": clients_out,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    os.chmod(CLIENTS_JSON, stat.S_IRUSR | stat.S_IWUSR)

    print(f"[wg-easy] Sync selesai! {len(clients_out)} client siap dijalankan:")
    print(f"  - Range IP        : {clients_out[0]['ip']} s.d. {clients_out[-1]['ip']}")
    print(f"  - Endpoint        : {endpoint_host}:{endpoint_port}")
    print(f"  - AllowedIPs      : {allowed_ips}")
    print(f"  - Server PubKey   : {server_pubkey}")
    print(f"  - PresharedKey    : {'ADA (otomatis dipakai)' if clients_out[0]['preshared_key'] else 'Tidak ada'}")
    print(f"  - File metadata   : {CLIENTS_JSON}")


def cmd_delete(client: WgEasyClient) -> None:
    prefix = os.environ.get("WG_EASY_CLIENT_PREFIX", "dummy-").strip() or "dummy-"
    existing = client.list_clients()
    targets = [c for c in existing if str(c.get("name", "")).startswith(prefix)]

    if not targets:
        print(f"[wg-easy] Tidak ada client dengan prefix '{prefix}' untuk dihapus.")
        return

    print(f"[wg-easy] Menghapus {len(targets)} client dengan prefix '{prefix}'...")
    for idx, c in enumerate(targets, 1):
        client.delete_client(str(c["id"]))
        if idx % 25 == 0 or idx == len(targets):
            print(f"  - Deleted {idx}/{len(targets)}")

    if CLIENTS_JSON.exists():
        CLIENTS_JSON.unlink()
        print(f"[wg-easy] File lokal {CLIENTS_JSON} ikut dihapus.")
    print("[wg-easy] Cleanup di wg-easy selesai!")


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] not in ("sync", "delete"):
        print("Usage: wg_easy_sync.py <sync|delete> [--force]", file=sys.stderr)
        sys.exit(1)

    command = sys.argv[1]
    force = "--force" in sys.argv or os.environ.get("FORCE_SYNC", "false").lower() == "true"

    base_url = os.environ.get("WG_EASY_URL", "").strip()
    username = os.environ.get("WG_EASY_USERNAME", "").strip()
    password = os.environ.get("WG_EASY_PASSWORD", "").strip()

    if not base_url or not username or not password:
        print(
            "[wg-easy] ERROR: WG_EASY_URL, WG_EASY_USERNAME, dan WG_EASY_PASSWORD wajib diisi di .env!",
            file=sys.stderr,
        )
        sys.exit(1)

    if password == "GANTI_DENGAN_PASSWORD_WG_EASY":
        print(
            "[wg-easy] ERROR: WG_EASY_PASSWORD masih placeholder. Isi password wg-easy kamu di .env!",
            file=sys.stderr,
        )
        sys.exit(1)

    client = WgEasyClient(base_url, username, password)
    client.login()

    if command == "sync":
        cmd_sync(client, force=force)
    elif command == "delete":
        cmd_delete(client)


if __name__ == "__main__":
    main()
