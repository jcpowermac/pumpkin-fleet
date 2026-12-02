#!/usr/bin/env bash
# 15-ensure-data-disks.sh [--dry-run] — give every game node its world disk.
#
# The world lives on a ZFS volume the PVE host owns, pool/mcdata/<node>, attached to the VM
# as a raw device (scsi1). That is what makes a rebuild safe: `qm destroy --purge` removes
# what PVE created (scsi0, in `pool`), and not a path PVE did not create — verified on pve3
# with a throwaway VMID: created pool/test-mcdata, attached it as /dev/zvol/..., destroyed
# the VM with --purge, and the zvol was still there
# (docs/superpowers/specs/2026-11-26-fleet-plugin-gitops-design.md §2b).
#
# This script cannot lose a world. It never destroys a zvol, never detaches scsi1, and
# refuses when a VM's scsi1 is already backed by something else — that disk may hold
# someone's world and detaching it is not a rebuild step. Every node is decided before any
# node is acted on, so one unsafe VM stops the run with nothing created or attached.
# --dry-run decides the same way, prints the commands and runs none of them.
#
# Runs on the laptop. Reads pve3 over ssh; the only writes are `zfs create` for a missing
# zvol and `qm set --scsi1` for a VM that has no scsi1 yet.
#
# This is step 1 of the rebuild order — a bare volume attached, nothing copied, and the world
# is still on `scsi0` when it finishes. Next: `ssh core@<ip> ls /dev/disk/by-id` and set
# FLEET_DATA_DEV in configs/pins.env to the scsi1 entry (a host zvol is slot-derived there, so
# nothing else can name it), then the deploy, then 25-migrate-data.sh. Attaching this disk is
# not migrating onto it, and `20-create-nodes.sh` refuses until the migration is proven.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
source configs/pins.env

DRY_RUN=0
ONLY=()
ONLY_NEXT=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --only=*) ONLY+=("${arg#--only=}") ;;
    --only) ONLY_NEXT=1 ;;
    *)
      if ((ONLY_NEXT)); then
        ONLY+=("$arg")
        ONLY_NEXT=0
      else
        echo "usage: ${0##*/} [--dry-run] [--only <node>]..." >&2
        exit 2
      fi
      ;;
  esac
done
((ONLY_NEXT)) && { echo "${0##*/}: --only needs a node name" >&2; exit 2; }

NODES=(
  "${VMID_LOBBY}:lobby"
  "${VMID_KNIGHTED}:knighted"
  "${VMID_SURVIVAL}:survival"
  "${VMID_NEOFORGE}:neoforge"
)

# `--only lobby` gives one node its world disk and leaves the others' attachments alone. An
# unknown name is an error, never an empty run: this script's whole value is that it decides
# every node before acting on any, and a run that decided nothing would look identical to one
# that finished.
if ((${#ONLY[@]})); then
  selected=()
  for want in "${ONLY[@]}"; do
    matched=0
    for entry in "${NODES[@]}"; do
      IFS=: read -r _ name <<<"$entry"
      if [ "$name" = "$want" ]; then
        selected+=("$entry")
        matched=1
      fi
    done
    if (( ! matched )); then
      echo "${0##*/}: no node named '$want' (this fleet: lobby knighted survival neoforge)" >&2
      exit 2
    fi
  done
  NODES=("${selected[@]}")
  echo "only: ${NODES[*]}"
fi

actions=()
for entry in "${NODES[@]}"; do
  IFS=: read -r vmid node <<<"$entry"
  zvol="pool/mcdata/$node"
  dev="/dev/zvol/$zvol"
  echo "== ${vmid} ${node} ${dev}"

  # An unanswerable probe is not a missing dataset: `zfs list` exiting non-zero also means ssh
  # did not reach pve3, and reading that as "missing" plans a `zfs create` over a zvol that
  # exists and holds a world. The create then fails "dataset already exists" and `set -e` aborts
  # the run *after* earlier nodes' `qm set` already landed.
  if probe="$(ssh "$PVE_HOST" zfs list -H -o name "$zvol" 2>&1)"; then
    echo "   zvol exists — not touching it"
  elif grep -qi 'does not exist' <<<"$probe"; then
    echo "   zvol missing — needs creating (${MC_DATA_DISK_GB}G)"
    # -p: `zfs create` does not create a missing parent, and a fresh host has no
    # pool/mcdata at all. Without it the first real run aborts here with
    # "parent 'pool/mcdata' does not exist" (the probe used a top-level pool/test-mcdata).
    actions+=("zfs create -p -V ${MC_DATA_DISK_GB}G $zvol")
  else
    echo "REFUSE: cannot tell whether ${zvol} exists — pve3 answered with:" >&2
    echo "        ${probe:-<no output at all>}" >&2
    echo "        Nothing was created or attached." >&2
    exit 1
  fi

  config="$(ssh "$PVE_HOST" qm config "$vmid")" \
    || { echo "VM $vmid is not on $PVE_HOST — nothing attached, nothing created" >&2; exit 1; }
  scsi1="$(sed -n 's/^scsi1: //p' <<<"$config")"
  if [[ -z "$scsi1" ]]; then
    echo "   scsi1 absent — needs attaching"
    actions+=("qm set $vmid --scsi1 $dev")
  else
    # `qm config` prints the volume as it was attached plus its options: <backing>,size=...
    backing="${scsi1%%,*}"
    [[ "$backing" == "$dev" ]] || {
      echo "REFUSE: VM ${vmid} (${node}) already has scsi1 backed by '${backing}', not '${dev}'." >&2
      echo "        That disk is in use; detaching or overwriting it is a human decision, not a rebuild step." >&2
      exit 1
    }
    echo "   scsi1 already ${dev} — not touching it"
  fi
done

if ((DRY_RUN)); then
  echo "-- dry run: nothing created, nothing attached, would run:"
  for action in ${actions[@]+"${actions[@]}"}; do echo "   \$ $action"; done
  exit 0
fi
# bash 3.2 (macOS) treats an empty "${a[@]}" as unbound under set -u; the + guard is the
# portable spelling of "zero or more".
for action in ${actions[@]+"${actions[@]}"}; do
  echo "\$ $action"
  # shellcheck disable=SC2086  # the action is a command line, split on purpose
  ssh "$PVE_HOST" $action
done
if ((${#actions[@]} == 0)); then
  echo "OK: every node already has pool/mcdata/<node> attached as scsi1"
else
  echo "OK: applied ${#actions[@]} action(s)"
fi
