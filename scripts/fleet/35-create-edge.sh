#!/usr/bin/env bash
# 35-create-edge.sh — create the fleet edge (LXC 106): unprivileged traefik at 10.10.10.10.
# Runs on the laptop, over ssh to pve3.
#
# WHY A COMMUNITY-SCRIPTS LXC AND NOT THE UCORE VM THE PARENT DESIGN PLANNED.  See
# docs/superpowers/specs/2026-11-30-edge-day-one-design.md Approaches 1: an unprivileged container
# shares pve3's kernel, and so does authentik — the VM would have bought a kernel boundary the fleet
# does not otherwise rely on, to run one Go binary. What makes that safe is asserted below rather than
# assumed, and asserted here at creation, where a wrong answer is cheap.
#
# WHY THE HARDENING IS A SECOND `pct set` RATHER THAN INSTALLER FLAGS.  The installer's own flag set
# is not a contract we control; `-features`/`-onboot` may or may not be forwarded to `pct create`
# depending on its version. `pct set` after the create always works for those two. `unprivileged` is
# the one that cannot be flipped after the fact, so it is asserted, not set — if it is ever wrong,
# the only fix is `pct destroy` and a re-run, which is why a failure here prints that.
#
# WHY IT REFUSES TO TOUCH AN EXISTING 106.  Its only state is /etc/traefik/acme.json: the Let's
# Encrypt account key and the issued certificates. Destroying the container means a fresh ACME
# account and a fresh issuance against rate limits that are per-account — so recreating the edge is
# a decision, not a side effect of re-running a script. Nothing here ever destroys anything.
set -euo pipefail

REPO=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
# shellcheck source=/dev/null
source "$REPO/configs/pins.env"

DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    *) echo "usage: ${0##*/} [--dry-run]" >&2; exit 2 ;;
  esac
done

# The raw installer behind community-scripts.org/scripts/traefik. Pinned by path so the code the
# edge is built from can be read before it runs; it sources the shared core itself.
INSTALLER_URL="https://raw.githubusercontent.com/community-scripts/ProxmoxVE/main/ct/traefik.sh"

# var_os is checked by the installer before it offers the OS menu: set here, so a non-interactive
# run over ssh cannot stop at a prompt nobody can see. Debian 13, not Alpine — apt and journalctl.
CREATE_CMD="env var_os=debian bash -c 'curl -fsSL $INSTALLER_URL | bash -s -- \\
  --CTID $VMID_TRAEFIK --hostname traefik -CPU $EDGE_CPU -RAM $EDGE_MEM_MB -HD $EDGE_DISK_GB \\
  -BR $EDGE_BRIDGE -IP4 $IP_TRAEFIK/24 -GW $FLEET_GW -storage $PVE_VM_STORAGE'"

# nesting=0: a reverse proxy never needs to mount a container, and it is the isolation knob that
# matters most in an unprivileged CT. onboot: the edge answers the WAN; a host reboot that leaves it
# down takes the fleet's HTTPS with it.
HARDEN_CMD="pct set $VMID_TRAEFIK -onboot 1 -features nesting=0 && pct reboot $VMID_TRAEFIK"

if ((DRY_RUN)); then
  echo "would run on $PVE_HOST:"
  echo "  $CREATE_CMD"
  echo "  $HARDEN_CMD"
  echo "  # ACME account address read from CT 150:/root/acme-email at deploy time (never here)"
  exit 0
fi

# An ID in use by a VM as well as a CT would make `pct create` fail in the middle of the installer,
# so both namespaces are checked before anything is downloaded.
# The header row's first field is never a VMID, so no --noheader flag (spelled three ways across PVE
# versions) is needed for this to be exact.
if ssh "$PVE_HOST" pct list | awk -v id="$VMID_TRAEFIK" '$1 == id {found = 1} END {exit !found}' \
  || ssh "$PVE_HOST" qm list 2>/dev/null | awk -v id="$VMID_TRAEFIK" '$1 == id {found = 1} END {exit !found}'; then
  echo "35-create-edge.sh: CTID/VMID $VMID_TRAEFIK already exists on $PVE_HOST." >&2
  echo "  This script never destroys. If that is what you want: ssh $PVE_HOST pct destroy $VMID_TRAEFIK" >&2
  echo "  and accept losing /etc/traefik/acme.json (the LE account key and every issued cert)." >&2
  exit 1
fi

# Read raw and strip here; the same nested-ssh trap AGENTS.md warns about. An empty address is a
# refusal, not a warning: ACME sends expiry and account-recovery mail there, so an account created
# without one cannot be recovered by whoever owns it.
ACME_EMAIL=$(ssh "$PVE_HOST" pct exec 150 cat /root/acme-email | tr -d '\r\n[:space:]')
if [[ -z "$ACME_EMAIL" ]]; then
  echo "35-create-edge.sh: CT 150:/root/acme-email is missing, empty, or unreadable." >&2
  echo "  Write the address there (one line, chmod 600) — it is deliberately not in the repo." >&2
  exit 1
fi

echo "creating LXC $VMID_TRAEFIK (traefik, $IP_TRAEFIK/24 via $EDGE_BRIDGE)"
ssh "$PVE_HOST" bash -s <<EOF
set -eu
$CREATE_CMD
$HARDEN_CMD
EOF

# Asserted, in the order that makes a partial failure readable. `pct config` is the same file PVE
# boots the container from, so what is checked here is what a restart would honour.
CONFIG=$(ssh "$PVE_HOST" pct config "$VMID_TRAEFIK")
status=0
check() {  # check <label> <expectation present|absent> <grep -E pattern>
  local label=$1 want=$2 pattern=$3 found
  if grep -Eq "$pattern" <<<"$CONFIG"; then found=present; else found=absent; fi
  if [[ $found == "$want" ]]; then
    echo "  ok   $label"
  else
    echo "  FAIL $label (expected $want, got $found)" >&2
    status=1
  fi
}
check "unprivileged: 1"     present '^unprivileged: *1$'
check "onboot: 1"           present '^onboot: *1$'
check "no nesting feature"  absent  '^features:.*nesting=1'
check "no host bind mount"  absent  '^mp0:'

if ((status)); then
  echo "35-create-edge.sh: LXC $VMID_TRAEFIK was created but is not hardened as the design requires." >&2
  echo "  unprivileged cannot be set after the fact — destroy and re-run. The others are 'pct set'." >&2
  exit 1
fi

cat <<EOF

LXC $VMID_TRAEFIK is up at $IP_TRAEFIK. Next:
  scripts/fleet/40-deploy-edge.sh          # config from configs/traefik, then traefik validate
  ssh $PVE_HOST pct exec $VMID_TRAEFIK traefik version   # and keep pins.env's TRAEFIK_VERSION honest
EOF
