#!/usr/bin/env bash
# The edge create script, against a stub pve3: what it refuses, what it prints, and what it asserts.
# Nothing here reaches 172.31.12.99. The stub `ssh` records every call and answers from two state
# files, so a test can make 106 exist or not, and make it hardened or not.
set -uo pipefail

REPO=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
CREATE=$REPO/scripts/fleet/35-create-edge.sh
CANARY=acme-canary@example.invalid

fail() { echo "FAIL: $*" >&2; exit 1; }

GOOD_CONFIG='hostname: traefik
unprivileged: 1
onboot: 1
memory: 1024
net0: name=eth0,bridge=vmbr1,ip=10.10.10.10/24,gw=10.10.10.1
rootfs: local-lvm:vm-106-disk-0,size=4G
'

# --- the stub host ---------------------------------------------------------------------------
stub_bin() {  # stub_bin <dir> — writes an `ssh` that answers from $EDGE_PCT_LIST / $EDGE_CONFIG
  mkdir -p "$1"
  cat > "$1/ssh" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$EDGE_CALLS"
while [[ "${1:0:2}" == "-o" ]]; do shift 2; done   # ssh -o options precede the host
shift                                        # the host
cmd="$*"
case "$cmd" in
  *"pct list"*)          printf '%s' "$EDGE_PCT_LIST" ;;
  *"qm list"*)           : ;;
  *acme-email*)          printf '%s\n' "$EDGE_ACME_EMAIL" ;;
  *"pct config"*)        printf '%s' "$EDGE_CONFIG" ;;
  "bash -s"|"bash -s ") printf 'installer ran\n' ;;
  *)                     : ;;
esac
exit "${EDGE_SSH_EXIT:-0}"
STUB
  chmod 755 "$1/ssh"
}

run() {  # run <workdir> [extra args…] — echoes combined output; exit code is the script's
  local work=$1; shift
  EDGE_PCT_LIST="$EDGE_PCT_LIST" EDGE_CONFIG="$EDGE_CONFIG" EDGE_ACME_EMAIL="$EDGE_ACME_EMAIL" \
  EDGE_CALLS="$work/calls.log" PATH="$work/bin:$PATH" bash "$CREATE" "$@" 2>&1
}

# --- 1. an existing 106 is a refusal, and this script never destroys --------------------------
work=$(mktemp -d); stub_bin "$work/bin"; EDGE_PCT_LIST="106 running
"; EDGE_CONFIG="$GOOD_CONFIG"; EDGE_ACME_EMAIL="$CANARY"
out=$(run "$work"); code=$?
[[ $code -ne 0 ]] || fail "an existing 106 was accepted"
grep -q 106 <<<"$out" || fail "the refusal does not name the VMID: $out"
grep -qi destroy <<<"$(cat "$work/calls.log" 2>/dev/null)" && fail "the script destroyed something"
rm -rf "$work"

# --- 2. --dry-run names every hardening flag and touches nothing ------------------------------
work=$(mktemp -d); stub_bin "$work/bin"; EDGE_PCT_LIST=""; EDGE_CONFIG="$GOOD_CONFIG"; EDGE_ACME_EMAIL="$CANARY"
out=$(run "$work" --dry-run); code=$?
[[ $code -eq 0 ]] || fail "--dry-run exited $code: $out"
for want in "--CTID 106" "-IP4 10.10.10.10/24" "-GW 10.10.10.1" "-BR vmbr1" "-onboot 1" "nesting=0"; do
  grep -qF -- "$want" <<<"$out" || fail "--dry-run never names $want: $out"
done
[[ -s "$work/calls.log" ]] && fail "--dry-run contacted pve3: $(cat "$work/calls.log")"
rm -rf "$work"

# --- 3. a clean run passes, and the ACME address never reaches the terminal --------------------
work=$(mktemp -d); stub_bin "$work/bin"; EDGE_PCT_LIST=""; EDGE_CONFIG="$GOOD_CONFIG"; EDGE_ACME_EMAIL="$CANARY"
out=$(run "$work"); code=$?
[[ $code -eq 0 ]] || fail "clean run exited $code: $out"
grep -q "ok   unprivileged: 1" <<<"$out" || fail "no unprivileged assertion: $out"
grep -qF "$CANARY" <<<"$out" && fail "the ACME address was printed"
grep -q "pct exec 150 cat /root/acme-email" "$work/calls.log" || fail "the address was never fetched from CT 150"
rm -rf "$work"

# --- 4. a container that came out nested fails the run ----------------------------------------
work=$(mktemp -d); stub_bin "$work/bin"; EDGE_PCT_LIST=""; EDGE_ACME_EMAIL="$CANARY"
EDGE_CONFIG="unprivileged: 1
onboot: 1
features: nesting=1
"
out=$(run "$work"); code=$?
[[ $code -ne 0 ]] || fail "a nesting=1 edge was accepted"
grep -q nesting <<<"$out" || fail "the failure does not say which assertion broke: $out"
rm -rf "$work"

# --- 5. an unreadable /root/acme-email stops before anything is created ------------------------
work=$(mktemp -d); stub_bin "$work/bin"; EDGE_PCT_LIST=""; EDGE_CONFIG="$GOOD_CONFIG"; EDGE_ACME_EMAIL="  "
out=$(run "$work"); code=$?
[[ $code -ne 0 ]] || fail "an empty ACME address was accepted"
grep -q "pct list" "$work/calls.log" || fail "the refusal happened before the CTID check could run"
grep -qi "installer ran\|curl -fsSL" "$work/calls.log" && fail "the installer ran despite the missing address"
rm -rf "$work"

echo "ok"
