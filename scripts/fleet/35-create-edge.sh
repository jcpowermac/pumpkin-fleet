#!/usr/bin/env bash
# 35-create-edge.sh — create the fleet edge (LXC 106): unprivileged traefik at 10.10.10.10.
# Runs on the laptop, over ssh to pve3.
#
# WHY AN UNPRIVILEGED LXC AND NOT THE UCORE VM THE PARENT DESIGN PLANNED.  See
# docs/superpowers/specs/2026-11-30-edge-day-one-design.md Approaches 1: an unprivileged container
# shares pve3's kernel, and so does authentik — a VM would have bought a kernel boundary the fleet
# does not otherwise rely on, to run one Go binary. What makes the container safe is asserted here at
# creation, where a wrong answer is cheap.
#
# WHY NOT community-scripts' traefik installer.  It was the first choice and it does not survive
# automation: its confirmation reads from /dev/tty, so over ssh it exits ("User exited script") with
# nothing created, and working around that costs a PTY and a slower, less reproducible run. What that
# installer produces is a Debian LXC plus a GitHub release binary, so this script does those two
# things directly — and pins the version and verifies its sha256, which the installer cannot: it
# always takes `latest`.
#
# WHY IT REFUSES TO TOUCH AN EXISTING 106.  Its only state is /etc/traefik/acme.json: the Let's
# Encrypt account key and every issued certificate. Recreating the edge means a fresh ACME account
# and a fresh issuance against per-account rate limits, so it is a decision, not a side effect of a
# re-run. Nothing here ever destroys anything.
set -euo pipefail

# The house idiom `CDPATH= cd` makes this `cd` immune to a hostile CDPATH. shellcheck reads
# the empty assignment prefix as `VAR= cmd` and warns SC1007 about a space that is not there.
# shellcheck disable=SC1007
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

TEMPLATE_GLOB="debian-13-standard_*_amd64.tar.zst"
TEMPLATE_DIR=/var/lib/vz/template/cache

if ((DRY_RUN)); then
  echo "would run on $PVE_HOST:"
  echo "  pct create $VMID_TRAEFIK local:vztmpl/${TEMPLATE_GLOB} --hostname traefik \\"
  echo "    --unprivileged 1 --features nesting=0 --onboot 1 --cores $EDGE_CPU --memory $EDGE_MEM_MB \\"
  echo "    --rootfs $PVE_VM_STORAGE:$EDGE_DISK_GB \\"
  echo "    --net0 name=eth0,bridge=$EDGE_BRIDGE,ip=$IP_TRAEFIK/24,gw=$FLEET_GW --nameserver '1.1.1.1 1.0.0.1'"
  echo "  pct start $VMID_TRAEFIK"
  echo "  pct exec $VMID_TRAEFIK -- <install traefik $TRAEFIK_VERSION from its GitHub release, sha256-verified,"
  echo "      as a systemd service running as the unprivileged traefik user>"
  echo "  pct config $VMID_TRAEFIK   # assert: unprivileged, onboot, no nesting, no host mount"
  exit 0
fi

# A VMID is shared between containers and VMs, and the Debian template has to exist before `pct
# create` can use it — both are checked before anything is created, so a missing template is not
# discovered half-built.
if ssh "$PVE_HOST" pct list | awk -v id="$VMID_TRAEFIK" '$1 == id {found = 1} END {exit !found}' \
  || ssh "$PVE_HOST" qm list 2>/dev/null | awk -v id="$VMID_TRAEFIK" '$1 == id {found = 1} END {exit !found}'; then
  echo "35-create-edge.sh: CTID/VMID $VMID_TRAEFIK already exists on $PVE_HOST." >&2
  echo "  This script never destroys. If that is what you want: ssh $PVE_HOST pct destroy $VMID_TRAEFIK" >&2
  echo "  and accept losing /etc/traefik/acme.json (the LE account key and every issued cert)." >&2
  exit 1
fi
ssh "$PVE_HOST" "ls $TEMPLATE_DIR/$TEMPLATE_GLOB >/dev/null" || {
  echo "35-create-edge.sh: no $TEMPLATE_GLOB in $TEMPLATE_DIR on $PVE_HOST." >&2
  echo "  pveam update && pveam download local debian-13-standard_<newest>_amd64.tar.zst" >&2
  exit 1
}

# The header row's first field is never a VMID, so no --noheader flag (spelled three ways across PVE
# versions) is needed anywhere above.
echo "creating LXC $VMID_TRAEFIK (traefik, $IP_TRAEFIK/24 via $EDGE_BRIDGE)"
ssh "$PVE_HOST" bash -s <<EOF
set -eu
tpl=\$(ls -1 $TEMPLATE_DIR/$TEMPLATE_GLOB | tail -1)
pct create $VMID_TRAEFIK "local:vztmpl/\${tpl##*/}" \\
  --hostname traefik --unprivileged 1 --features nesting=0 --onboot 1 \\
  --cores $EDGE_CPU --memory $EDGE_MEM_MB --rootfs $PVE_VM_STORAGE:$EDGE_DISK_GB \\
  --net0 name=eth0,bridge=$EDGE_BRIDGE,ip=$IP_TRAEFIK/24,gw=$FLEET_GW \\
  --nameserver '1.1.1.1 1.0.0.1' \\
  --description 'fleet edge: traefik, 80/443 only'
pct start $VMID_TRAEFIK
sleep 8
pct exec $VMID_TRAEFIK -- bash -s <<'INNER'
set -eu
export DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8
v="$TRAEFIK_VERSION"
command -v curl >/dev/null || { apt-get update -qq; apt-get install -y -qq curl ca-certificates >/dev/null; }
# Pinned and checksum-verified: the edge is the only thing in the fleet a stranger can reach, so its
# binary arrives the way every other fleet artifact does.
curl -fsSL "https://github.com/traefik/traefik/releases/download/v\${v}/traefik_v\${v}_checksums.txt" -o /tmp/sums
want=\$(awk -v f="traefik_v\${v}_linux_amd64.tar.gz" '\$2==f {print \$1}' /tmp/sums)
test -n "\$want"
curl -fsSL "https://github.com/traefik/traefik/releases/download/v\${v}/traefik_v\${v}_linux_amd64.tar.gz" -o /tmp/t.tgz
echo "\$want  /tmp/t.tgz" | sha256sum -c
tar -xzf /tmp/t.tgz -C /tmp traefik
install -m 0755 /tmp/traefik /usr/local/bin/traefik
rm -f /tmp/traefik /tmp/t.tgz /tmp/sums
id -u traefik >/dev/null 2>&1 || useradd --system --home /etc/traefik --shell /usr/sbin/nologin traefik
install -d -o traefik -g traefik -m 0750 /etc/traefik /etc/traefik/dynamic /var/log/traefik
cat >/etc/systemd/system/traefik.service <<'UNIT'
[Unit]
Description=Traefik (fleet edge)
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=/usr/local/bin/traefik --configFile=/etc/traefik/traefik.yml
Restart=always
RestartSec=2
User=traefik
Group=traefik
AmbientCapabilities=CAP_NET_BIND_SERVICE
CapabilityBoundingSet=CAP_NET_BIND_SERVICE
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=/etc/traefik /var/log/traefik

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable traefik >/dev/null
# The Debian standard image ships sshd. The edge is administered with pct exec, so that listener would
# be a thing to patch and nothing to use — and "80 and 443" is the assertion this container lives by.
systemctl disable --now ssh >/dev/null 2>&1 || true
apt-get remove -y -qq openssh-server >/dev/null 2>&1 || true
# Not started: traefik refuses to run without a config, and 40-deploy-edge.sh is what supplies one.
/usr/local/bin/traefik version | head -2
INNER
EOF

# Asserted, in the order that makes a partial failure readable. `pct config` is the file PVE boots
# the container from, so what is checked here is what a restart would honour.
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
check "unprivileged: 1"    present '^unprivileged: *1$'
check "onboot: 1"          present '^onboot: *1$'
check "no nesting feature" absent  '^features:.*nesting=1'
check "no host bind mount" absent  '^mp0:'

if ((status)); then
  echo "35-create-edge.sh: LXC $VMID_TRAEFIK exists but is not hardened as the design requires." >&2
  echo "  unprivileged cannot be set after the fact — destroy and re-run; the rest are 'pct set'." >&2
  exit 1
fi

cat <<EOF

LXC $VMID_TRAEFIK is up at $IP_TRAEFIK with traefik $TRAEFIK_VERSION installed but not started. Next:
  scripts/fleet/40-deploy-edge.sh        # configs/traefik -> validate -> start
  ssh $PVE_HOST pct exec $VMID_TRAEFIK ss -tlnp          # must show 80 and 443 only
EOF
