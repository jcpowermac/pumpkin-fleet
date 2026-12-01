#!/usr/bin/env bash
# The edge create script, against a stub pve3: what it refuses, what it prints, what it asserts.
# Nothing here reaches 172.31.12.99. The stub `ssh` records every call and answers from state files,
# so a test can make 106 exist or not, the template missing or present, the container hardened or not.
set -uo pipefail

REPO=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
CREATE=$REPO/scripts/fleet/35-create-edge.sh

fail() { echo "FAIL: $*" >&2; exit 1; }

GOOD_CONFIG='hostname: traefik
unprivileged: 1
onboot: 1
memory: 1024
net0: name=eth0,bridge=vmbr1,ip=10.10.10.10/24,gw=10.10.10.1
rootfs: pool:vm-106-disk-0,size=4G
'

stub_bin() {  # stub_bin <dir> — an `ssh` that answers from EDGE_PCT_LIST / EDGE_CONFIG / EDGE_LS_EXIT
  mkdir -p "$1"
  cat > "$1/ssh" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$EDGE_CALLS"
while [[ "${1:0:2}" == "-o" ]]; do shift 2; done   # ssh -o options precede the host
shift                                        # the host
cmd="$*"
case "$cmd" in
  *template/cache*)      exit "${EDGE_LS_EXIT:-0}" ;;
  *"pct list"*)          printf '%s' "$EDGE_PCT_LIST" ;;
  *"qm list"*)           : ;;
  *"pct config"*)        printf '%s' "$EDGE_CONFIG" ;;
  bash\ -s|bash\ -s\ *)  cat > "$EDGE_STDIN"; printf 'stub ran: %s\n' "$cmd" ;;
  *)                     printf 'stub ran: %s\n' "$cmd" ;;
esac
exit 0
STUB
  chmod 755 "$1/ssh"
}

run() {  # run <workdir> [args…] — combined output; the script's exit code becomes $?
  local work=$1; shift
  EDGE_PCT_LIST="$EDGE_PCT_LIST" EDGE_CONFIG="$EDGE_CONFIG" EDGE_LS_EXIT="${EDGE_LS_EXIT:-0}" \
  EDGE_CALLS="$work/calls.log" EDGE_STDIN="$work/stdin.log" \
  TRAEFIK_VERSION="$(grep '^TRAEFIK_VERSION=' "$REPO/configs/pins.env" | cut -d= -f2)" PATH="$work/bin:$PATH" bash "$CREATE" "$@" 2>&1
}

# --- 1. an existing 106 is a refusal, and this script never destroys --------------------------
work=$(mktemp -d); stub_bin "$work/bin"
EDGE_PCT_LIST="106 running
"; EDGE_CONFIG="$GOOD_CONFIG"
out=$(run "$work"); code=$?
[[ $code -ne 0 ]] || fail "an existing 106 was accepted"
grep -q 106 <<<"$out" || fail "the refusal does not name the VMID: $out"
grep -qi destroy <<<"$(cat "$work/calls.log")" && fail "the script destroyed something"
rm -rf "$work"

# --- 2. --dry-run names every hardening flag and touches nothing ------------------------------
work=$(mktemp -d); stub_bin "$work/bin"; EDGE_PCT_LIST=""; EDGE_CONFIG="$GOOD_CONFIG"
out=$(run "$work" --dry-run); code=$?
[[ $code -eq 0 ]] || fail "--dry-run exited $code: $out"
for want in "pct create 106" "--unprivileged 1" "--features nesting=0" "--onboot 1" \
            "--rootfs pool:4" "ip=10.10.10.10/24"; do
  grep -qF -- "$want" <<<"$out" || fail "--dry-run never names $want: $out"
done
[[ -s "$work/calls.log" ]] && fail "--dry-run contacted pve3: $(cat "$work/calls.log")"
rm -rf "$work"

# --- 3. a clean run creates it and passes every assertion --------------------------------------
work=$(mktemp -d); stub_bin "$work/bin"; EDGE_PCT_LIST=""; EDGE_CONFIG="$GOOD_CONFIG"
out=$(run "$work"); code=$?
[[ $code -eq 0 ]] || fail "clean run exited $code: $out"
grep -q "ok   unprivileged: 1" <<<"$out" || fail "no unprivileged assertion: $out"
# The create runs inside the script shipped to pve3 on stdin, so that is where the evidence lives.
grep -q "pct create 106" "$work/stdin.log" || fail "pct create never ran: $(cat "$work/stdin.log")"
grep -q "sha256sum -c" "$work/stdin.log" || fail "the traefik binary would arrive unverified"
grep -q "openssh-server" "$work/stdin.log" || fail "sshd would survive the build, and 22 would listen"
rm -rf "$work"

# --- 4. a container that came out nested fails the run ----------------------------------------
work=$(mktemp -d); stub_bin "$work/bin"; EDGE_PCT_LIST=""
EDGE_CONFIG='unprivileged: 1
onboot: 1
features: nesting=1
'
out=$(run "$work"); code=$?
[[ $code -ne 0 ]] || fail "a nesting=1 edge was accepted"
grep -q nesting <<<"$out" || fail "the failure does not say which assertion broke: $out"
rm -rf "$work"

# --- 5. no Debian template stops it before anything is created ----------------------------------
work=$(mktemp -d); stub_bin "$work/bin"; EDGE_PCT_LIST=""; EDGE_CONFIG="$GOOD_CONFIG"; EDGE_LS_EXIT=1
out=$(run "$work"); code=$?
[[ $code -ne 0 ]] || fail "a missing template was accepted"
grep -qi "pveam download" <<<"$out" || fail "the refusal does not say how to fix it: $out"
grep -q "pct create" "$work/calls.log" && fail "pct create ran without a template"
rm -rf "$work"

echo "ok"
