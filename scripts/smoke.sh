#!/usr/bin/env bash
# Read-only smoke check against a running instance.
# Usage: scripts/smoke.sh [base_url]   (default: http://127.0.0.1:8000)
# Exits non-zero if any check fails. Safe to run against the hosted site.
set -u
BASE="${1:-http://127.0.0.1:8000}"
fail=0

check() { # name, grep-pattern, url
  if curl -sf --max-time 10 "$3" 2>/dev/null | grep -q "$2"; then
    echo "PASS: $1"
  else
    echo "FAIL: $1  ($3)"; fail=1
  fi
}

check "leaderboard renders"        "Leaderboard"                "$BASE/"
check "combined tab renamed"       "Combined</a>"               "$BASE/"
check "include-inactive filter"    "Include inactive players"   "$BASE/"
check "movers renders"             "Movers"                     "$BASE/movers"
check "movers filter present"      "Include inactive players"   "$BASE/movers"
check "meets renders"              "Meets"                      "$BASE/meets"
check "schools avg-combined"       "Avg Combined"               "$BASE/schools"
check "ingest grids"               "matchBatchForm"             "$BASE/ingest"
check "how-it-works renamed"       "Combined rating"            "$BASE/how-it-works"
check "healthz"                    "ok"                         "$BASE/healthz"

# Player page (follow the first player link on the leaderboard).
plink=$(curl -sf --max-time 10 "$BASE/" 2>/dev/null | grep -oE '/players/[0-9]+' | head -1)
if [ -n "$plink" ]; then
  check "player page" "edit…" "$BASE$plink"
  check "player edit page" "Edit player" "$BASE$plink/edit"
else
  echo "SKIP: player page (no players)"
fi

# Meet detail (only when meets exist).
mlink=$(curl -sf --max-time 10 "$BASE/meets" 2>/dev/null | grep -oE '/meets/[0-9]+' | head -1)
if [ -n "$mlink" ]; then
  check "meet detail actions" "edit meet" "$BASE$mlink"
  check "meet edit page" "Edit meet" "$BASE$mlink/edit"
else
  echo "SKIP: meet pages (no meets)"
fi

# Auth posture: /login is 303 when auth is disabled, 200 when enabled.
code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "$BASE/login")
case "$code" in
  200|303) echo "PASS: /login posture ($code)" ;;
  *) echo "FAIL: /login posture ($code)"; fail=1 ;;
esac

exit $fail