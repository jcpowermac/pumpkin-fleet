#!/usr/bin/env bash
# 45-prove-release.sh — prove every game server image on a throwaway VM, then delete the VM.
#
# Why this exists. The fleet kept a canary node: one production VM running the unreleased build of
# one server out of four. That is the worst of both — a node a player can reach runs bytes nobody has
# proven, and the other three servers reach `stable` having been exercised by nothing. This inverts it:
# no machine a player can reach ever runs a build that has not been proven, and the machine that does
# the proving exists only for this run. `configs/pins.env` states the same rule as a pin.
#
# What a run does:
#   1. create VMID_PROVE on the promoted OS tag, from the same qcow2 and Ignition template
#      20-create-nodes.sh uses — no scsi1, no zvol, no data dir: a proof VM has nothing to lose,
#      which is what makes destroying it unconditional and safe;
#   2. wait for ssh and for the deployment the template asks for to be the booted one;
#   3. cycle every game server in containers/images.json through it — boot, real status ping, clean
#      SIGTERM stop, one at a time (scripts/fleet/prove-images.py);
#   4. destroy it, and print the promote commands for whatever passed.
#
# The destroy is in an EXIT trap: a run that fails halfway still deletes the VM, because a proof VM
# left running is a VM someone will mistake for a node six months from now.
#
# Ownership. The VM is created with `description: fleet-prove`. If VMID_PROVE is already a VM this
# script did not create, it refuses rather than destroying someone's machine. One it *did* create is
# reused (a fresh VM costs a qcow2 import plus a 5-10 minute ostree rebase; `--recreate` forces a clean
# machine, `--keep` leaves it up for another run).
#
# What a pass is worth: the image runs on this architecture, the server starts, its mods/plugins load
# far enough to answer a status query, a world generates, and it stops on SIGTERM (a server that cannot
# is losing world state on every update). What it is not: a deploy. The quadlet unit, the zvol mount
# and podman auto-update are per-node, and deploying the node is what proves those.
#
# Usage (from the laptop):
#   scripts/fleet/45-prove-release.sh                    # prove PROVE_CHANNEL, then delete
#   scripts/fleet/45-prove-release.sh --channel stable   # check the promoted set (e.g. after a rollback)
#   scripts/fleet/45-prove-release.sh --recreate|--keep|--dry-run
set -euo pipefail
# shellcheck disable=SC1007
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
cd "$ROOT"
# shellcheck disable=SC1007
set -a; source configs/pins.env; set +a

MARKER="fleet-prove"
CHANNEL="$PROVE_CHANNEL"
RECREATE=0
KEEP=0
DRY_RUN=0
CHANNEL_NEXT=0
for arg in "$@"; do
  case "$arg" in
    --channel=*) CHANNEL="${arg#--channel=}" ;;
    --channel) CHANNEL_NEXT=1 ;;
    --recreate) RECREATE=1 ;;
    --keep) KEEP=1 ;;
    --dry-run) DRY_RUN=1 ;;
    *)
      if ((CHANNEL_NEXT)); then CHANNEL="$arg"; CHANNEL_NEXT=0
      else echo "usage: ${0##*/} [--channel TAG] [--recreate] [--keep] [--dry-run]" >&2; exit 2; fi ;;
  esac
done
((CHANNEL_NEXT)) && { echo "${0##*/}: --channel needs a tag" >&2; exit 2; }

command -v butane >/dev/null || { echo "butane not found (scripts/fleet/20-create-nodes.sh needs it too)" >&2; exit 1; }

# The fleet's own VMIDs, so a mistyped VMID_PROVE can never point at one of them. Read from the pins
# rather than restated: this fleet renamed four nodes inside a week, and a hardcoded list here would be
# a lie by the next rename.
FLEET_VMIDS="$VMID_LOBBY $VMID_KNIGHTED $VMID_SURVIVAL $VMID_NEOFORGE $VMID_VELOCITY $VMID_AUTHENTIK $VMID_TRAEFIK $VMID_SPIKE"
if [[ " $FLEET_VMIDS " == *" $VMID_PROVE "* ]]; then
  echo "REFUSE: VMID_PROVE=$VMID_PROVE is a fleet VM (one of: $FLEET_VMIDS)." >&2
  echo "        This script destroys VMID_PROVE when it finishes. Point it at a free VMID in" >&2
  echo "        configs/pins.env instead." >&2
  exit 1
fi

# The servers and the registry come from the same two sources the rig and the deploy read, so this
# script never keeps its own list of what the fleet runs.
read -r REGISTRY SERVERS <<<"$(python3 -c '
import json, sys
sys.path.insert(0, "scripts/fleet")
import nodes
manifest = json.load(open("containers/images.json"))
print(nodes.REGISTRY, " ".join(e["name"] for e in manifest if e.get("type") in nodes.SERVER_TYPES))')"

echo "== proof VM: ${VMID_PROVE} prove ${IP_PROVE} ${OS_IMAGE}:${OS_TAG} ${MEM_MB_PROVE} MB"
echo "== proving: ${SERVERS} at :${CHANNEL}"
if ((DRY_RUN)); then
  python3 scripts/fleet/prove-images.py --dry-run --node prove --channel "$CHANNEL"
  echo "would create ${VMID_PROVE} (checking pve3 has ${MEM_MB_PROVE} MB + 1 GB free first), prove the"
  echo "above, then: qm destroy ${VMID_PROVE} --purge"
  exit 0
fi

# Room for the biggest server type's container, or creating this VM is how the fleet gets OOM-killed
# instead. MEM_MB_PROVE is sized from scripts/fleet/nodes.py's largest limit.
FREE_MB=$(ssh "$PVE_HOST" "awk '/^MemAvailable:/{print int(\$2/1024)}' /proc/meminfo")
if (( FREE_MB < MEM_MB_PROVE + 1024 )); then
  echo "REFUSE: ${PVE_HOST} has ${FREE_MB} MB available and the proof VM wants ${MEM_MB_PROVE} MB plus" >&2
  echo "        1 GB of slack. Creating it would push the running fleet into the OOM killer." >&2
  exit 1
fi

# The same Ignition the nodes get, so the proof VM is a node in every way that matters to the image
# under test: same base qcow2, same rebase, same ssh key. sssd's bind credential comes from CT 150
# exactly as 20-create-nodes.sh reads it (see its comment on why that quoting is the way it is).
SSHKEY="$(cat "$CORE_SSH_PUB_KEY_FILE")"
SSSD_RAW="$(ssh "$PVE_HOST" pct exec 150 cat /root/ldap-user-password)" \
  || { echo "authentik LXC 150 unreadable — sssd bind credential unavailable" >&2; exit 1; }
read -r SSSD_BIND_USER SSSD_BIND_AUTHTOK _ <<<"$SSSD_RAW"
[[ -n "$SSSD_BIND_USER" && -n "$SSSD_BIND_AUTHTOK" ]] \
  || { echo "authentik LXC 150 unreadable — sssd bind credential unavailable" >&2; exit 1; }

mkdir -p build/nodes
SPIKE_HOSTNAME=prove SPIKE_IP4="${IP_PROVE}/24" FLEET_GW="$FLEET_GW" \
UCORE_IMAGE="$OS_IMAGE" UCORE_TAG="$OS_TAG" CORE_SSH_PUB_KEY="$SSHKEY" \
IP_AUTHENTIK="$IP_AUTHENTIK" SSSD_BIND_USER="$SSSD_BIND_USER" SSSD_BIND_AUTHTOK="$SSSD_BIND_AUTHTOK" \
envsubst '${SPIKE_HOSTNAME} ${SPIKE_IP4} ${FLEET_GW} ${UCORE_IMAGE} ${UCORE_TAG} ${CORE_SSH_PUB_KEY} ${IP_AUTHENTIK} ${SSSD_BIND_USER} ${SSSD_BIND_AUTHTOK}' \
  < templates/fleet.ign.butane > build/nodes/prove.butane
butane -r build/nodes/prove.butane > build/nodes/prove.ign
python3 -m json.tool build/nodes/prove.ign >/dev/null
ssh "$PVE_HOST" mkdir -p /var/coreos/snippets
scp -q build/nodes/prove.ign "${PVE_HOST}:/var/coreos/snippets/prove.ign"

# Deleted unless --keep, whether this run created the VM or found a marked one waiting: "tested on a
# temporary machine … then deleted" is the operator's requirement, and a proof VM left up between runs is
# a VM someone mistakes for a node. --keep is the escape hatch, and it is what makes the next run fast.
cleanup() {
  local code=$?
  [[ -n "${lock_dir:-}" ]] && rm -rf "$lock_dir"
  if (( KEEP )); then
    echo "   ${VMID_PROVE} kept (ssh core@${IP_PROVE}; destroy with: qm destroy ${VMID_PROVE} --purge)"
  elif (( ours )); then
    ssh "$PVE_HOST" "qm stop $VMID_PROVE 2>/dev/null || true; qm destroy $VMID_PROVE --purge" \
      && echo "   ${VMID_PROVE} destroyed" \
      || echo "MANUAL ACTION: ${VMID_PROVE} was NOT destroyed — run: qm destroy ${VMID_PROVE} --purge" >&2
  fi
  ssh "$PVE_HOST" "rm -f /var/coreos/snippets/prove.ign" 2>/dev/null \
    || echo "MANUAL ACTION: /var/coreos/snippets/prove.ign left on ${PVE_HOST}" >&2
  if (( code != 0 )); then
    echo "NOTHING WAS PROMOTED: the proof failed (exit ${code}). Fix the image or the rig, then re-run." >&2
  fi
}
trap cleanup EXIT
# Ctrl-C (or a kill) must still delete the VM: a proof VM left running is a VM someone mistakes for a
# node. bash only runs the EXIT trap on a signal if the signal has a handler that exits.
trap 'exit 130' INT
trap 'exit 143' TERM

# Only delete a VM this run is allowed to own: the one it created, or one already carrying the marker.
# Set after the marker check below, so the refuse path ("that VM is not mine") can never fall through to
# `qm destroy` of a production node.
ours=0

EXISTS="$(ssh "$PVE_HOST" "qm status $VMID_PROVE >/dev/null 2>&1 && echo yes || echo no")"
if [[ "$EXISTS" == "yes" ]]; then
  DESC="$(ssh "$PVE_HOST" "qm config $VMID_PROVE | sed -n 's/^description: //p'")"
  if [[ "$DESC" != "$MARKER" ]]; then
    echo "REFUSE: VM ${VMID_PROVE} exists and is not a proof VM (description: ${DESC:-<none>})." >&2
    echo "        This script destroys VMID_PROVE when it finishes, and will not destroy a machine it" >&2
    echo "        did not create. Point VMID_PROVE at a free VMID in configs/pins.env." >&2
    exit 1
  fi
  if (( RECREATE )); then
    echo "   ${VMID_PROVE} is a proof VM and --recreate was asked: rebuilding it"
    ssh "$PVE_HOST" "qm stop $VMID_PROVE 2>/dev/null || true; qm destroy $VMID_PROVE --purge"
    EXISTS=no
  else
    echo "   reusing proof VM ${VMID_PROVE} (pass --recreate for a clean machine)"
  fi
fi

# One run owns the machine: each run destroys the VM on the way out, so two runs against one machine make
# the survivor report the images it was booting as failures. mkdir is the atomic bit — flock(1) would be
# the obvious tool, but this runs from a laptop that does not have it. A run killed with SIGKILL leaves
# the directory behind, and the holder's pid decides whether that is stale. shortcut: pid-liveness
# reclaim races (microseconds, both runs human-triggered); upgrade if that ever bites.
lock_dir="${TMPDIR:-/tmp}/fleet-prove-${VMID_PROVE}.lock"
if ! mkdir "$lock_dir" 2>/dev/null; then
  holder=$(cat "$lock_dir/pid" 2>/dev/null || true)
  if [[ -n "$holder" ]] && kill -0 "$holder" 2>/dev/null; then
    echo "another 45-prove-release.sh (pid $holder) owns ${VMID_PROVE}; it destroys that VM when it exits" >&2
    exit 1
  fi
  echo "   reclaiming the ${VMID_PROVE} lock left by pid ${holder:-<unknown>}"
  if ! rm -rf "$lock_dir" || ! mkdir "$lock_dir"; then
    echo "cannot take the ${VMID_PROVE} lock at $lock_dir" >&2
    exit 1
  fi
fi
echo $$ > "$lock_dir/pid"
ours=1

# A proof VM's host key changes every time it is rebuilt, and a known host with a changed key is a hard
# ssh failure (not an accept-new one). Rotating the entry makes the next run work, and leaving nothing
# behind means a stale key cannot follow the IP to whatever VM comes next.
ssh-keygen -R "$IP_PROVE" >/dev/null 2>&1 || true

if [[ "$EXISTS" != "yes" ]]; then
  ssh "$PVE_HOST" bash -s <<EOF
set -euo pipefail
VMID=$VMID_PROVE
IMG=/tmp/ucore-spike-fcos-${FCOS_BUILD}.qcow2
[[ -s "\$IMG" ]] || { echo "missing \$IMG — build the spike base first (scripts/spike/)" >&2; exit 1; }
qm create \$VMID --name prove --cores ${SPIKE_CORES} --memory ${MEM_MB_PROVE} --cpu host \\
  --net0 virtio,bridge=${PVE_BRIDGE} --scsihw virtio-scsi-pci \\
  --agent enabled=1 --tablet 1 --vga serial0 --serial0 socket \\
  --description "$MARKER"
qm set \$VMID --scsi0 "${PVE_VM_STORAGE}:0,import-from=\$IMG"
qm resize \$VMID scsi0 ${SPIKE_DISK_GB}G
qm set \$VMID --ide2 ${PVE_VM_STORAGE}:cloudinit
qm set \$VMID --boot order=scsi0
qm set \$VMID --cicustom vendor=fleet:snippets/prove.ign
qm set \$VMID --ciupgrade 0
qm set \$VMID --ipconfig0 ip=${IP_PROVE}/24,gw=${FLEET_GW}
qm start \$VMID
echo "   \$VMID started"
EOF
fi

  # First boot rebases onto $OS_IMAGE:$OS_TAG (~5-10 min on a cold ghcr.io cache) and reboots, so "ssh
  # answers" is not enough: that deployment has to be the booted one before an image is proven on it.
  # This waits on a *reused* VM too — a run that reboots mid-rebase would otherwise prove images on the
  # OS the template was not asking for. State-driven poll, same shape as scripts/spike/40-wait-rebase.sh.
  started_at=$(date +%s)
  while :; do
    elapsed=$(( $(date +%s) - started_at ))
    if (( elapsed > ${WAIT_MAX_SECS:-1500} )); then
      echo "TIMEOUT after ${elapsed}s: ${VMID_PROVE} never booted ${OS_IMAGE}:${OS_TAG}" >&2
      ssh "$PVE_HOST" "qm status $VMID_PROVE; qm config $VMID_PROVE | grep -E '^(net0|scsi0|ide2)'" || true
      exit 1
    fi
    if BOOTED=$(ssh -o BatchMode=yes -o ConnectTimeout=5 -o StrictHostKeyChecking=accept-new \
        "core@$IP_PROVE" 'rpm-ostree status --booted' 2>/dev/null) \
        && [[ "$BOOTED" =~ ${OS_IMAGE}:${OS_TAG}([^[:alnum:]_.-]|$) ]]; then
      echo "   ${VMID_PROVE} booted on ${OS_IMAGE}:${OS_TAG} (${elapsed}s)"
      break
    fi
    booted_line=$(sed -n '4p' <<<"${BOOTED:-}" | tr -s ' ')
    echo "   [${elapsed}s] not on ${OS_IMAGE}:${OS_TAG} yet: ${booted_line:-<no ssh>}"
    sleep "${WAIT_INTERVAL:-15}"
  done

# One rig, every server, one at a time: a pass means all four game images boot and stop clean on the
# same machine, which is the thing a canary node could never say about the other three.
if ! python3 scripts/fleet/prove-images.py --node prove --channel "$CHANNEL"; then
  exit 1
fi

echo
echo "proven at :${CHANNEL}. To promote a server, move :stable to the digest just proven:"
# The digest promote.sh accepts is the one ghcr serves for a published tag (Docker-Content-Digest), which
# for these images is the multi-arch index. podman's local .Digest is the amd64 manifest *inside* that
# index and would be refused, so ask the registry rather than the machine that ran the images.
api_repo="${REGISTRY#ghcr.io/}"
accept='application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.oci.image.manifest.v1+json'
for server in $SERVERS; do
  digest=$(
    tok=$(curl -fsS --max-time 20 "https://ghcr.io/token?service=ghcr.io&scope=repository:${api_repo}/${server}:pull" \
          | sed -n 's/.*"token":"\([^"]*\)".*/\1/p')
    [[ -n "$tok" ]] || exit 1
    curl -fsSI --max-time 20 -H "Authorization: Bearer $tok" -H "Accept: $accept" \
      "https://ghcr.io/v2/${api_repo}/${server}/manifests/${CHANNEL}" | tr -d '\r' \
      | awk 'tolower($1)=="docker-content-digest:"{print $2}'
  ) || digest=""
  printf '  %-9s %-72s gh workflow run containers.yml -f image=%s -f digest=%s\n' \
    "$server" "${digest:-<no digest from ghcr>}" "$server" \
    "${digest:-sha256:<digest of ${CHANNEL} from ghcr>}"
done
echo "  (channels move per server: promoting knighted does not move lobby, survival or neoforge)"
