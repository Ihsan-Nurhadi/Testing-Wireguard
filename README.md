# WireGuard 200 Dummy Clients Stress Test (`wg-easy` v15)

Project ini menggunakan **1 container Docker + 200 Linux network namespaces (`netns`)** dengan teknik resmi [WireGuard netns](https://www.wireguard.com/netns/) untuk menguji apakah server WireGuard & GUI **wg-easy** di VPS tetap stabil atau crash saat 200 peer aktif secara bersamaan.

### Fitur Utama (Opsi B — `wg-easy` Auto-Sync)
- **Otomatis buat 200 client** (`dummy-001` s.d. `dummy-200`) lewat REST API `wg-easy` v15 — langsung muncul di dashboard GUI tanpa klik `+ New` 200 kali.
- **Otomatis download config** masing-masing client (termasuk `PresharedKey`, `Server PublicKey`, `Endpoint`, `Port`, dan `IP`).
- **Otomatis hubungkan 200 client** dalam 1 container ringan dan tampilkan status handshake real-time.
- **Otomatis hapus** semua client `dummy-*` dari GUI `wg-easy` setelah stress test selesai.

> **Catatan keamanan:** File `.env` dan folder `output/` sudah masuk `.gitignore` sehingga **username, password, dan private key tidak akan ikut ter-push ke GitHub**.

> **Catatan pengujian:** Untuk hasil paling bersih, jalankan container ini dari **VPS/mesin Linux lain**. Jika dijalankan di VPS yang sama dengan `wg-easy`, beban CPU/RAM client dan server akan berbagi di satu mesin.

---

## 1. Push ke GitHub (dari komputer lokal)

```bash
git init
git add .
git commit -m "WireGuard 200-peer stress test for wg-easy"
git branch -M main
git remote add origin <URL_REPO_GITHUB_KAMU>
git push -u origin main
```

---

## 2. Clone & Isi `.env` di VPS

```bash
git clone <URL_REPO_GITHUB_KAMU>
cd "Dummy Wireguard"
cp .env.example .env
nano .env
```

Isi bagian ini di `.env`:
```env
SYNC_MODE=wg-easy
WG_EASY_URL=http://dev.nayakacloud.com:51821
WG_EASY_USERNAME=admin
WG_EASY_PASSWORD=PASSWORD_WG_EASY_KAMU
PEER_COUNT=200
```

> **Penting:** Pastikan **2FA/TOTP** pada akun `wg-easy` tersebut sedang **nonaktif** agar login API berhasil.
>
> `WG_ENDPOINT_HOST`, `WG_ENDPOINT_PORT`, dan `WG_SERVER_PUBLIC_KEY` boleh dikosongkan karena otomatis dibaca dari config yang diunduh dari `wg-easy`!

---

## 3. Jalankan Stress Test

```bash
docker compose up -d --build
docker compose logs -f
```

Container akan otomatis:
1. Login ke `wg-easy` (`POST /api/session`, fallback HTTP Basic Auth).
2. Membuat 200 client `dummy-001` .. `dummy-200` di GUI `wg-easy`.
3. Mengunduh config + `PresharedKey` ke `output/clients.json`.
4. Menyalakan 200 `netns` WireGuard dan mulai mengirim keepalive + traffic (`ping`).

Contoh output log setiap 10 detik:
```text
[17:02:10] Peers: 200 | Handshake Aktif (<180s): 200/200 | RX: 1.42MB | TX: 1.51MB | Mem: 245/2048MB | Load: 0.42, 0.25, 0.14
```

Buka juga dashboard **`http://dev.nayakacloud.com:51821`** — kamu bisa lihat langsung apakah 200 client `dummy-*` muncul aktif/hijau dan apakah GUI-nya tetap responsif atau lambat/crash.

Cek status manual kapan saja:
```bash
docker exec wg-stress /app/scripts/status.sh
```

---

## 4. Pantau Kesehatan Server VPS

```bash
# Cek CPU & RAM real-time
htop
# Cek apakah kernel WireGuard mengalami error
sudo dmesg -T | tail -n 30
# Cek jumlah handshake di dalam container wg-easy (ganti nama container jika berbeda)
docker exec wg-easy wg show wg0 latest-handshakes | awk '$2>0' | wc -l
```

### Variasi Skenario Tes (ubah di `.env`, lalu `docker compose up -d --force-recreate`)
1. **Tes burst sekaligus:** `RAMP_UP_DELAY=0`
2. **Tes beban handshake saja:** `TRAFFIC_MODE=handshake`
3. **Tes beban ping lebih padat:** `TRAFFIC_MODE=ping` dan `PING_INTERVAL=2`
4. **Tes bertahap:** mulai dari `PEER_COUNT=50` → `100` → `200` (dengan `FORCE_SYNC=true` saat menaikkan jumlah)

---

## 5. Live Monitoring Dashboard (Grafik Real-time)

Project ini sudah dilengkapi dashboard web ringan untuk memantau **`wg-easy` dari luar** hanya bermodalkan URL, username, dan password di `.env`:
- **Grafik Client Online vs Total** (real-time)
- **Grafik Throughput RX / TX (KB/s)**
- **Grafik Latensi API `wg-easy` (ms)** — untuk deteksi dini GUI lambat/timeout/crash
- **Top 10 Client** berdasarkan pemakaian data + **Donut distribusi status**
- **Tabel Client** dengan pencarian, filter (`Online` / `Offline` / `Dummy` / `Non-dummy`), dan sorting

> **Catatan:** Dashboard ini **tidak** menampilkan CPU/RAM VPS karena API `wg-easy` tidak menyediakan metrik OS. Untuk CPU/RAM VPS, gunakan agent tambahan seperti Glances, Netdata, atau Node Exporter.

**Cara 1 — Jalankan langsung dengan Python (Windows / Linux, tanpa Docker):**
```bash
python scripts/dashboard.py
```
Lalu buka **`http://localhost:3021`** di browser.

**Cara 2 — Jalankan lewat Docker:**
```bash
docker compose --profile dashboard up -d --build wg-dashboard
```
Lalu buka **`http://<IP_HOST>:3021`** di browser.

---

## 6. Stop & Hapus Semua `dummy-*` dari GUI `wg-easy`

1. Hentikan container & bersihkan 200 `netns`:
   ```bash
   docker compose down
   ```

2. Hapus otomatis semua client `dummy-*` dari GUI `wg-easy`:
   ```bash
   docker compose run --rm -e ACTION=cleanup-remote wg-stress
   ```

---

## Alternatif: Opsi A (Tanpa Login API / GUI Tetap Bersih)

Jika tidak ingin menaruh username/password `wg-easy` di `.env`:
1. Set `SYNC_MODE=generate`, isi `WG_SERVER_PUBLIC_KEY`, `WG_ENDPOINT_HOST`, dan `WG_ENDPOINT_PORT` di `.env`.
2. Generate keypair: `docker compose run --rm -e ACTION=generate wg-stress`
3. Inject ke container `wg-easy`: `docker exec -i wg-easy wg addconf wg0 /dev/stdin < output/server_peers.conf`
4. Jalankan: `docker compose up -d`
