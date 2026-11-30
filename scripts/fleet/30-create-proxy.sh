#!/usr/bin/env bash
# 30-create-proxy.sh — create the Velocity proxy VM (VMID 205): one fresh FCOS VM, no data disk.
# Runs on the laptop, over ssh to pve3.
#
# WHY THERE IS NO scsi1 HERE, WHERE EVERY GAME VM HAS ONE. 15-ensure-data-disks.sh attaches the
# host-owned zvol pool/mcdata/<node> as scsi1 to each game VM, because a world is the one thing
# this fleet cannot regenerate and `qm destroy --purge` takes every volume PVE created with it.
# A proxy holds no world: /srv/velocity/data is velocity.toml, the forwarding secret, logs and
# the proxy's cache — all of it rebuilt by tasks/proxy.py, which generates a missing secret on
# the spot. A rotated secret is worth nothing on its own either, since each proxied backend
# holds the other copy and has to be redeployed to match. So a zvol here would buy a restore
# ritual for data whose only recovery path is a re-deploy, and 205's quadlet unit would then
# need the game nodes' ConditionPathIsMountPoint guard — which, with nothing ever mounted,
# would skip the proxy at every boot. tasks/proxy.py passes require_data_mount=False for the
# same reason; this script is that decision on the host side.
#
# WHY IT REFUSES TO DESTROY WHAT IS ALREADY THERE. 20-create-nodes.sh happily destroys and
# recreates its VMs because a rebuilt game node's world lives outside them, on the zvol. Here
# the opposite is true: the proxy's config and the fleet's one forwarding secret live on its own
# OS disk, so destroying 205 loses them and every node in PROXY_NODES must then be redeployed
# with the new secret. If that is what you want:
#
#   qm destroy 205 --purge
#   scripts/fleet/30-create-proxy.sh
#   uv run pyinfra inventory/hosts.py --limit velocity tasks/proxy.py
#   uv run pyinfra inventory/hosts.py --limit <each PROXY_NODES node> tasks/gameserver.py
#
# This script will not do that for you.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
set -a; source configs/pins.env; set +a

RENDER_ONLY=0
for arg in "$@"; do
  case "$arg" in
    --render-only) RENDER_ONLY=1 ;;
    *) echo "usage: ${0##*/} [--render-only]" >&2; exit 2 ;;
  esac
done

SSHKEY="$(cat "$CORE_SSH_PUB_KEY_FILE")"
command -v butane >/dev/null || { echo "butane not found" >&2; exit 1; }

# The same sssd bind credential the game nodes get, read from authentik LXC 150 rather than
# duplicated here. Render-only skips the fetch (it is a pve3 call). A VM booted with an empty
# bind dn joins no domain, so an unreadable 150 stops the run rather than producing a node whose
# cockpit login fails.
if ((RENDER_ONLY)); then
  SSSD_BIND_USER=""
  SSSD_BIND_AUTHTOK=""
else
  # Read the file raw and split it here. `pct exec 150 -- cut -d' ' …` cannot survive the ssh
  # hop: the laptop's shell eats the quotes around the space, so what pve3 runs is
  # `cut -d -f1,2`, which fails as "the delimiter must be a single character" and gets reported
  # here as an unreadable LXC. Same trap as docs/spike-notes.md's nested-ssh note.
  SSSD_RAW="$(ssh "$PVE_HOST" pct exec 150 cat /root/ldap-user-password)" \
    || { echo "authentik LXC 150 unreadable — sssd bind credential unavailable" >&2; exit 1; }
  read -r SSSD_BIND_USER SSSD_BIND_AUTHTOK _ <<<"$SSSD_RAW"
  [[ -n "$SSSD_BIND_USER" && -n "$SSSD_BIND_AUTHTOK" ]] \
    || { echo "authentik LXC 150 unreadable — sssd bind credential unavailable" >&2; exit 1; }
fi

NAME=velocity
VMID="$VMID_VELOCITY"
IP="$IP_VELOCITY"
echo "== ${VMID} ${NAME} ${IP} ${OS_IMAGE}:${OS_TAG}"

# The fleet's one Ignition template, same as the game nodes: static IP, uCore rebase, reboot.
mkdir -p "build/proxy"
((RENDER_ONLY)) || ssh "$PVE_HOST" mkdir -p /var/coreos/snippets
SPIKE_HOSTNAME="$NAME" SPIKE_IP4="$IP/24" FLEET_GW="$FLEET_GW" \
UCORE_IMAGE="$OS_IMAGE" UCORE_TAG="$OS_TAG" CORE_SSH_PUB_KEY="$SSHKEY" \
IP_AUTHENTIK="$IP_AUTHENTIK" SSSD_BIND_USER="$SSSD_BIND_USER" SSSD_BIND_AUTHTOK="$SSSD_BIND_AUTHTOK" \
envsubst '${SPIKE_HOSTNAME} ${SPIKE_IP4} ${FLEET_GW} ${UCORE_IMAGE} ${UCORE_TAG} ${CORE_SSH_PUB_KEY} ${IP_AUTHENTIK} ${SSSD_BIND_USER} ${SSSD_BIND_AUTHTOK}' \
  < templates/fleet.ign.butane > "build/proxy/${NAME}.butane"
butane -r "build/proxy/${NAME}.butane" > "build/proxy/${NAME}.ign"
python3 -m json.tool "build/proxy/${NAME}.ign" >/dev/null

if ((RENDER_ONLY)); then
  echo "OK: build/proxy/${NAME}.ign rendered (no pve3 contact, no sssd bind credential)"
  exit 0
fi

scp -q "build/proxy/${NAME}.ign" "${PVE_HOST}:/var/coreos/snippets/${NAME}.ign"

# The heredoc below is expanded here, on the laptop (SC2029/SC2087 are the exclusions in
# tests/test_fleet_scripts.py, not oversights).
ssh "$PVE_HOST" bash -s <<EOF
set -euo pipefail
# Refuse, never destroy: this VM's own useful state (velocity.toml and the fleet's forwarding
# secret) sits on its OS disk, unlike a game node's world on pool/mcdata/<node>. Checked first,
# so running this by accident on a live proxy says that instead of complaining about the image.
if qm status ${VMID} >/dev/null 2>&1; then
  echo "VMID ${VMID} already exists — refusing: this script never destroys a proxy" >&2
  echo "  its config and forwarding secret are on its OS disk, so a rebuild means rotating the" >&2
  echo "  secret and redeploying every node in PROXY_NODES; the recipe is in this file's header" >&2
  exit 1
fi
IMG=/tmp/ucore-spike-fcos-${FCOS_BUILD}.qcow2
[[ -s "\$IMG" ]] || { echo "missing \$IMG" >&2; exit 1; }
qm create ${VMID} --name ${NAME} --cores ${PROXY_CORES} --memory ${PROXY_MEM_MB} --cpu host \\
  --net0 virtio,bridge=${PVE_BRIDGE} --scsihw virtio-scsi-pci \\
  --agent enabled=1 --tablet 1 --vga serial0 --serial0 socket
qm set ${VMID} --scsi0 "${PVE_VM_STORAGE}:0,import-from=\$IMG"
qm resize ${VMID} scsi0 ${PROXY_DISK_GB}G
# No scsi1, on purpose: 15-ensure-data-disks.sh has no entry for ${NAME}, and /srv/velocity/data
# is a directory on the OS disk (see the header).
qm set ${VMID} --ide2 ${PVE_VM_STORAGE}:cloudinit
qm set ${VMID} --boot order=scsi0
qm set ${VMID} --cicustom vendor=fleet:snippets/${NAME}.ign
qm set ${VMID} --ciupgrade 0
qm set ${VMID} --ipconfig0 ip=${IP}/24,gw=${FLEET_GW}
qm start ${VMID}
echo "   ${VMID} started; it rebases onto ${OS_IMAGE}:${OS_TAG} on first boot (~5-10 min)"
EOF
