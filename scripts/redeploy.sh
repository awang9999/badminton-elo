#!/usr/bin/env bash
# Safe redeploy for the elo app: backup -> pull -> restart -> health check.
# Run ON the elo host (thinkcentre): bash /opt/elo/scripts/redeploy.sh
set -euo pipefail
cd /opt/elo
mkdir -p /root/elo-backups
BK="/root/elo-backups/pre-deploy-$(date +%F-%H%M%S).db"
sqlite3 data/elo.db ".backup $BK"
echo "backup: $BK"
# keep the 10 most recent pre-deploy backups
ls -1t /root/elo-backups/pre-deploy-*.db | tail -n +11 | xargs -r rm -f
git pull
systemctl restart elo
sleep 3
systemctl is-active elo
if curl -sf http://127.0.0.1:8000/healthz >/dev/null; then
  echo "health OK"
else
  echo "health check FAILED — inspect: journalctl -u elo -n 30"
  exit 1
fi