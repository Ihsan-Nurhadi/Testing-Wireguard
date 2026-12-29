#!/usr/bin/env python3
"""Generate WireGuard keypairs, server peer config, and cleanup script."""

import ipaddress
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

OUTPUT_DIR = Path(os.environ.get("OUTPUT_DIR", "/app/output"))
CLIENTS_JSON = OUTPUT_DIR / "clients.json"
SERVER_PEERS_CONF = OUTPUT_DIR / "server_peers.conf"
REMOVE_PEERS_SH = OUTPUT_DIR / "remove_peers.sh"
CLIENT_CONFS_DIR = OUTPUT_DIR / "client_configs"


def wg_genkey() -> str:
    return subprocess.check_output(["wg", "genkey"], text=True).strip()


def wg_pubkey(private_key: str) -> str:
    return subprocess.check_output(
        ["wg", "pubkey"], input=private_key + "\n", text=True
    ).strip()


def main() -> None:
    force = "--force" in sys.argv
    if CLIENTS_JSON.exists() and not force:
        print(f"[generate] {CLIENTS_JSON} sudah ada. Lewati generate (gunakan --force untuk buat ulang).")
        return

    peer_count = int(os.environ.get("PEER_COUNT", "200"))
    subnet_str = os.environ.get("WG_TUNNEL_SUBNET", "10.8.0.0/24")
    server_tunnel_ip = os.environ.get("WG_SERVER_TUNNEL_IP", "10.8.0.1")
    start_offset = int(os.environ.get("WG_START_OFFSET", "10"))
    endpoint_host = os.environ.get("WG_ENDPOINT_HOST", "dev.nayakacloud.com")
    endpoint_port = int(os.environ.get("WG_ENDPOINT_PORT", "2021"))
    server_pubkey = os.environ.get("WG_SERVER_PUBLIC_KEY", "").strip()
    allowed_ips = os.environ.get("WG_ALLOWED_IPS", subnet_str)
    keepalive = int(os.environ.get("WG_KEEPALIVE", "25"))
    export_confs = os.environ.get("EXPORT_CLIENT_CONFS", "false").lower() == "true"

    network = ipaddress.IPv4Network(subnet_str, strict=False)
    server_ip_obj = ipaddress.IPv4Address(server_tunnel_ip)

    # Kumpulkan daftar IP host yang tersedia (lewati IP server & offset awal)
    all_hosts = [ip for ip in network.hosts() if ip != server_ip_obj]
    if start_offset < 1:
        start_offset = 1
    # Offset berdasarkan indeks host terakhir octet / urutan host di subnet
    start_index = start_offset - 1
    available_hosts = all_hosts[start_index:]

    if len(available_hosts) < peer_count:
        print(
            f"[generate] ERROR: Subnet {subnet_str} dengan offset {start_offset} hanya punya "
            f"{len(available_hosts)} IP tersedia, padahal butuh {peer_count} peer.",
            file=sys.stderr,
        )
        print(
            "[generate] Solusi: perbesar subnet (misal /22) atau kurangi WG_START_OFFSET / PEER_COUNT.",
            file=sys.stderr,
        )
        sys.exit(1)

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    if export_confs:
        CLIENT_CONFS_DIR.mkdir(parents=True, exist_ok=True)

    print(f"[generate] Membuat {peer_count} keypair WireGuard...")
    clients = []
    peer_blocks = [
        "# Auto-generated dummy WireGuard peers untuk stress test\n"
        "# Terapkan ke VPS TANPA restart dengan:\n"
        "#   sudo wg addconf wg0 output/server_peers.conf\n"
    ]
    remove_lines = [
        "#!/usr/bin/env bash",
        "set -euo pipefail",
        'IFACE="${1:-wg0}"',
        f'echo "Menghapus {peer_count} dummy peer dari interface $IFACE..."',
    ]

    width = max(3, len(str(peer_count)))
    for i in range(1, peer_count + 1):
        name = f"dummy-{i:0{width}d}"
        ns_name = f"c-{i:0{width}d}"
        wg_iface = f"wg-{i:0{width}d}"
        ip_str = str(available_hosts[i - 1])

        priv = wg_genkey()
        pub = wg_pubkey(priv)

        clients.append(
            {
                "id": i,
                "name": name,
                "netns": ns_name,
                "iface": wg_iface,
                "ip": ip_str,
                "private_key": priv,
                "public_key": pub,
            }
        )

        peer_blocks.append(
            f"# {name}\n"
            f"[Peer]\n"
            f"PublicKey = {pub}\n"
            f"AllowedIPs = {ip_str}/32\n"
        )
        remove_lines.append(f'wg set "$IFACE" peer "{pub}" remove 2>/dev/null || true')

        if export_confs:
            conf_path = CLIENT_CONFS_DIR / f"{name}.conf"
            conf_path.write_text(
                f"[Interface]\n"
                f"PrivateKey = {priv}\n"
                f"Address = {ip_str}/32\n\n"
                f"[Peer]\n"
                f"PublicKey = {server_pubkey}\n"
                f"Endpoint = {endpoint_host}:{endpoint_port}\n"
                f"AllowedIPs = {allowed_ips}\n"
                f"PersistentKeepalive = {keepalive}\n",
                encoding="utf-8",
            )

    CLIENTS_JSON.write_text(
        json.dumps(
            {
                "endpoint_host": endpoint_host,
                "endpoint_port": endpoint_port,
                "subnet": subnet_str,
                "server_tunnel_ip": server_tunnel_ip,
                "allowed_ips": allowed_ips,
                "keepalive": keepalive,
                "clients": clients,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    os.chmod(CLIENTS_JSON, stat.S_IRUSR | stat.S_IWUSR)

    SERVER_PEERS_CONF.write_text("\n".join(peer_blocks), encoding="utf-8")
    REMOVE_PEERS_SH.write_text("\n".join(remove_lines) + "\necho \"Selesai.\"\n", encoding="utf-8")
    os.chmod(REMOVE_PEERS_SH, 0o755)

    print(f"[generate] Selesai! {peer_count} peer berhasil dibuat:")
    print(f"  - Range IP        : {clients[0]['ip']} s.d. {clients[-1]['ip']}")
    print(f"  - Metadata client : {CLIENTS_JSON}")
    print(f"  - Config VPS      : {SERVER_PEERS_CONF}")
    print(f"  - Script hapus    : {REMOVE_PEERS_SH}")
    if export_confs:
        print(f"  - Client .conf    : {CLIENT_CONFS_DIR}/ ({peer_count} file)")


if __name__ == "__main__":
    main()
