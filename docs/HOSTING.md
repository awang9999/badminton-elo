# Hosting (homelab)

The app is hosted on the homelab and served at **https://hsbadminton.alexander-wang.net**.

## Architecture

```
Internet
  → AT&T gateway (192.168.1.254): TCP 443 + 80 forwarded → 192.168.1.195
  → thinkcentre (Proxmox) CT 105 "elo" — unprivileged LXC, Debian 12, 2 vCPU / 1 GB / 8 GB
      ├─ Caddy (:80, :443)          TLS via Let's Encrypt (tls-alpn-01), security headers,
      │                              access log with rotation; the ONLY public listener
      ├─ uvicorn (127.0.0.1:8000)   elo.service — this app, login required (HS_AUTH_*),
      │                              --proxy-headers so secure cookies + real client IPs work
      └─ SQLite                     /opt/elo/data/elo.db (seeded from the season CSVs)
```

- **DNS**: Route53 zone `Z04325761YBHOSD0AF7RH`; record `hsbadminton.alexander-wang.net` A → WAN IP,
  TTL 60. The WAN IP is dynamic (AT&T fiber), so `elo-ddns.timer` (every 5 min) keeps the record
  current using the `homelab-elo-ddns` IAM user (scoped to route53 change/list on this zone only).
- **Backups**: `elo-backup.timer` (daily 03:30, `Persistent=true`) runs `sqlite3 .backup` →
  `/var/backups/elo/elo-<date>.db` (7-day local rotation) and uploads to
  `s3://elo-backups-alexander-wang-net/` (30-day lifecycle) using the `homelab-elo-backup` IAM user
  (scoped to Put/Get/List on that bucket only).
- **Code**: `/opt/elo` (git clone of this repo). The season CSVs are gitignored; they were copied to
  the CT directly at setup and ingested (318 matches / 20 meets / 37 placings).

## Secrets (root:root 600, never in git)

| Where | What |
|---|---|
| `/etc/elo/credentials` | `HS_AUTH_USER`, `HS_AUTH_PASS`, `HS_SECRET` (session-cookie signing) |
| `/root/.aws-ddns/{credentials,config}` | Route53 DDNS key (zone-scoped) |
| `/root/.aws-backup/{credentials,config}` | S3 backup key (bucket-scoped) |
| `/var/lib/caddy/` (caddy user) | Let's Encrypt account + cert keys |

Auth is active only because these env vars exist; remove them and restart `elo.service` to run open.

## Common operations

Inside the CT: `pct enter 105` from thinkcentre, or `ssh root@192.168.1.195` (LAN-only; port 22
is not forwarded). The desktop's key is installed in the CT's `authorized_keys`.

### LAN preview (before/without the public forward)

The app binds 127.0.0.1 inside the CT and Caddy only serves TLS for the hostname, so browsing
the CT's IP directly fails by design. From a LAN machine, tunnel to the app:

    ssh -L 8080:127.0.0.1:8000 root@192.168.1.195   # then open http://localhost:8080

```bash
systemctl status elo caddy elo-ddns.timer elo-backup.timer
journalctl -u elo -u caddy -f                  # live logs
systemctl restart elo                          # after a code update

# redeploy (as root; safe.directory for /opt/elo is already configured):
git -C /opt/elo pull && systemctl restart elo

# manual backup:
systemctl start elo-backup.service
# restore (example): download from S3, then
sqlite3 /var/tmp/restore.db ".backup /opt/elo/data/elo.db" && systemctl restart elo
```

### Match editing and raw data (maintenance routes)

- Every match on a player page has an **edit** link (`/matches/{id}/edit`):
  fix date, category, scores, winner, and seed/tier context, or delete the
  match (ratings and history recompute from what remains). Players and schools
  are managed with the player tools instead.
- `/admin/data` is a **hidden** raw-data browser (not linked from the site):
  browse any table (players, matches, meets, placings, ratings,
  rating_history), export per-table CSV/JSON, or download a full `.sql` dump
  (`/admin/export?format=sql`). The site login still applies.

### Redeploying

`scripts/redeploy.sh` (run on the elo host) is the safe path: it backs up
the database (`/root/elo-backups/pre-deploy-*.db`, last 10 kept), pulls,
restarts `elo.service`, and health-checks `/healthz`:

    bash /opt/elo/scripts/redeploy.sh

## Gateway setup (one-time, needs the AT&T gateway admin login)

1. **CGNAT gate**: gateway UI (http://192.168.1.254) → WAN/External IP must equal the egress IP
   (70.236.210.161 at time of writing), NOT 100.64–100.127.x (CGNAT would kill inbound entirely).
2. **Port-forward** TCP **443** and **80** → **192.168.1.195**. 443 is the critical one (Caddy's
   tls-alpn-01 challenges and renewals use it); 80 serves the HTTP→HTTPS redirect.
3. If the Let's Encrypt cert doesn't appear within a few minutes of forwarding, run
   `systemctl restart caddy` (Caddy stops retrying an order after a few failed attempts).

## Gotchas found during setup

- **DNS inside CTs**: PVE propagates the thinkcentre host's Tailscale MagicDNS (`100.100.100.100`)
  into every CT, but that resolver is unreachable inside a container without tailscaled → new CTs
  have no DNS. `elo-dns-fix.service` (sysinit oneshot) rewrites `/etc/resolv.conf` to the gateway +
  1.1.1.1 at boot. The same fix will be needed for any new CT on this host.
- **Caddy install**: v2.11.9 `.deb` from GitHub releases. The release's `checksums.txt` is stale —
  every asset mismatches on v2.11.8 and v2.11.9 (verified 2026-12-31) — so integrity was
  cross-checked instead: the `caddy` binary inside the `.deb` is byte-identical to the one in the
  release tarball. The Cloudsmith apt repo (Caddy's other official channel) currently has a key
  mismatch (signing key `ABA1F9B8875A6661` is not in their published `gpg.key`) — revisit when
  upgrading Caddy.
- **Stale root-owned log file**: a root:root `access.log` in `/var/log/caddy` (left by an early run)
  made Caddy fail to start with "permission denied"; deleting it let Caddy recreate the file as its
  own user.
- **Production CA pin**: after the pre-forward ACME challenges failed, Caddy fell back to Let's
  Encrypt's *staging* CA (browser-untrusted certs). The Caddyfile now pins `acme_ca` to the
  production directory explicitly.
- **AT&T NAT device picker**: shows vendor names only — every Proxmox virtual NIC reads
  "Proxmox Server Solutions GmbH", and the picker doesn't show IP/MAC. The Connected Devices page
  does show MAC/IP, and both lists share an order, so match the elo CT's position there (it was the
  2nd Proxmox entry; confirmed working 2026-12-31).
- **Old `rproxy` CT 101** (Alpine 3.16, EOL since 2024) was left stopped on thinkcentre — no longer
  used; candidate for deletion.

## Security posture

- Caddy is the only public listener; the app binds 127.0.0.1 inside the CT (verified with `ss -tlnp`).
- Site-wide login plus a per-IP rate limit (8 failed logins / 15 min window).
- Cookies: httponly, samesite=lax, secure (via `--proxy-headers` + X-Forwarded-Proto), 30-day expiry.
- Response headers: HSTS (1 year, host-only), nosniff, referrer-policy, X-Frame-Options DENY.
- IAM keys are least-privilege (one hosted zone / one bucket each); the CT is unprivileged, `onboot=1`.
- Public exposure is limited to this one subdomain; Proxmox UIs, the LLM API, and SSH stay private
  (per the homelab exposure matrix in `remote-access-plan.md`).