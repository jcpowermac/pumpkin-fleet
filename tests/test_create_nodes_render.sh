#!/usr/bin/env bash
# scripts/fleet/20-create-nodes.sh --render-only has to be usable from a machine that cannot
# reach pve3 at all: the node rebuild is reviewed from the rendered Ignition before anything
# is pushed to a host. So the render path may not ssh, scp, qm or pct, and may not read the
# sssd bind credential out of CT 150.
#
# Proof shape: HOME is an empty directory holding a *public* key only (pins.env reads
# CORE_SSH_PUB_KEY_FILE=$HOME/.ssh/id_ed25519.pub), so no private key exists anywhere and ssh
# could not authenticate even if it were tried; ssh/scp/qm/pct are stubbed onto PATH to record
# any call. Nothing here contacts 172.31.12.99.

set -u

REPO=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
CREATE=$REPO/scripts/fleet/20-create-nodes.sh
if [ ! -r "$CREATE" ]; then
  echo "FAIL: $CREATE is not readable"
  exit 1
fi
command -v butane >/dev/null || { echo "SKIP: butane not installed (brew install butane)"; exit 0; }

fail() { echo "FAIL: $1"; exit 1; }

work=$(mktemp -d) || exit 1
trap 'rm -rf "$work"' EXIT

home=$work/home; mkdir -p "$home/.ssh"
printf 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOFFLINERENDERNOTAPRIVATEKEY fleet@test\n' > "$home/.ssh/id_ed25519.pub"
[ -e "$home/.ssh/id_ed25519" ] && fail "test HOME carries a private key"

bin=$work/bin; mkdir -p "$bin"
: > "$work/calls.log"
for c in ssh scp qm pct; do
  cat > "$bin/$c" <<EOF
#!/usr/bin/env bash
echo "$c \$*" >> "$work/calls.log"
exit 1
EOF
  chmod +x "$bin/$c"
done

out=$(HOME="$home" PATH="$bin:$PATH" bash "$CREATE" --render-only 2>&1); code=$?
[ "$code" -eq 0 ] || fail "--render-only exited $code: $out"
[ -s "$work/calls.log" ] && fail "--render-only contacted pve3: $(cat "$work/calls.log")"

# The channel split, per node: three follow the promoted tag, the canary node the canary tag.
# The node list comes from the script's own NODES array, so adding a node cannot leave a
# hardcoded count behind asserting the wrong thing.
node_names=$(sed -n 's/^  "${VMID_[A-Z]*}:\([a-z]*\):.*/\1/p' "$CREATE")
[ -n "$node_names" ] || fail "could not read the node list out of $CREATE"
lines=$(grep -h "rpm-ostree rebase" "$REPO"/build/nodes/*.butane)
[ "$(wc -l <<<"$lines")" -eq "$(wc -w <<<"$node_names")" ] \
  || fail "expected one rebase line per node ($(wc -w <<<"$node_names")), got: $lines"
for n in $node_names; do
  # The .ign is what pve3 is handed; a render that produced no ignition is not a render.
  [ -s "$REPO/build/nodes/$n.ign" ] || fail "$n produced no ignition (build/nodes/$n.ign is empty)"
done
for n in lobby survival neoforge; do
  grep -q 'ostree-unverified-registry:ghcr.io/jcpowermac/pumpkin-os:stable' \
    "$REPO/build/nodes/$n.butane" || fail "$n is not on the stable OS channel: $lines"
done
grep -q 'ostree-unverified-registry:ghcr.io/jcpowermac/pumpkin-os:latest' \
  "$REPO/build/nodes/knighted.butane" || fail "canary node knighted is not on the canary tag: $lines"

# The guard must key on the rendered image, not on a hardcoded uCore grep: a node booted on
# pumpkin-os would otherwise rebase + reboot forever (docs/spike-notes.md §14).
for n in lobby knighted; do
  grep -q 'rpm-ostree status --booted 2>/dev/null | grep -q "ghcr.io/jcpowermac/pumpkin-os"' \
    "$REPO/build/nodes/$n.butane" || fail "$n kept the hardcoded uCore guard"
done

# Known limit of this mode, asserted so it cannot be mistaken for a deployable config: the
# sssd bind fields are empty because reading them is a pve3 call.
grep -q 'ldap_default_bind_dn = cn=,ou=users' "$REPO/build/nodes/lobby.butane" \
  || fail "--render-only leaked a bind credential into the render"

# `--only` rebuilds one node and leaves the rest alone — which is what a fleet with a lost VM
# needs, and what it must not silently become: a run that created nothing. Separate tree, so
# build/nodes/ keeps holding the four-node render the checks above read.
alt2=$work/only; mkdir -p "$alt2/scripts/fleet" "$alt2/configs" "$alt2/templates"
cp "$CREATE" "$alt2/scripts/fleet/20-create-nodes.sh"
cp "$REPO/templates/fleet.ign.butane" "$alt2/templates/"
cp "$REPO/configs/pins.env" "$alt2/configs/pins.env"
out3=$(HOME="$home" PATH="$bin:$PATH" bash "$alt2/scripts/fleet/20-create-nodes.sh" --render-only --only lobby 2>&1); code3=$?
[ "$code3" -eq 0 ] || fail "--only lobby --render-only exited $code3: $out3"
case "$out3" in *"only: 201:lobby:"*) ;; *) fail "--only did not say what it selected: $out3" ;; esac
if [ "$(ls "$alt2/build/nodes/" | wc -l | tr -d ' ')" != "2" ]; then
  fail "--only lobby rendered more than lobby: $(ls "$alt2/build/nodes/")"
fi
[ -s "$alt2/build/nodes/lobby.ign" ] || fail "--only lobby rendered no ignition"
[ -s "$work/calls.log" ] && fail "the --only render contacted pve3: $(cat "$work/calls.log")"

# A typo in the filter must not be a green run that rebuilt nothing.
out4=$(HOME="$home" PATH="$bin:$PATH" bash "$alt2/scripts/fleet/20-create-nodes.sh" --render-only --only lobbyy 2>&1); code4=$?
[ "$code4" -ne 0 ] || fail "--only lobbyy exited 0 without selecting any node"
case "$out4" in *lobbyy*) ;; *) fail "the --only failure did not name the value: $out4" ;; esac
out5=$(HOME="$home" PATH="$bin:$PATH" bash "$REPO/scripts/fleet/15-ensure-data-disks.sh" --dry-run --only lobbyy 2>&1); code5=$?
[ "$code5" -ne 0 ] || fail "15-ensure-data-disks.sh --only lobbyy exited 0"
case "$out5" in *lobbyy*) ;; *) fail "the disk script's --only failure did not name the value: $out5" ;; esac

# A node the fleet no longer has must refuse here too, and say what the fleet does have: `vanilla`
# and `plugins` live in muscle memory, and a script that accepted them would rebuild a VM the
# deploy task then refuses to deploy.
for retired in vanilla plugins; do
  out6=$(HOME="$home" PATH="$bin:$PATH" bash "$alt2/scripts/fleet/20-create-nodes.sh" --render-only --only "$retired" 2>&1); code6=$?
  [ "$code6" -ne 0 ] || fail "--only $retired (a retired node name) exited 0"
  case "$out6" in *"lobby knighted survival neoforge"*) ;; *) fail "--only $retired did not print the real fleet: $out6" ;; esac
done

# The render dir holds this run, not the history of the fleet: a stale render of a node that left
# the table would be diffed and reviewed as if it were live.
alt3=$work/stale; mkdir -p "$alt3/scripts/fleet" "$alt3/configs" "$alt3/templates" "$alt3/build/nodes"
cp "$CREATE" "$alt3/scripts/fleet/20-create-nodes.sh"
cp "$REPO/templates/fleet.ign.butane" "$alt3/templates/"
cp "$REPO/configs/pins.env" "$alt3/configs/pins.env"
printf 'stale\n' > "$alt3/build/nodes/plugins.butane"
printf 'stale\n' > "$alt3/build/nodes/vanilla.ign"
out7=$(HOME="$home" PATH="$bin:$PATH" bash "$alt3/scripts/fleet/20-create-nodes.sh" --render-only 2>&1); code7=$?
[ "$code7" -eq 0 ] || fail "the stale-render run exited $code7: $out7"
for leftover in plugins.butane plugins.ign vanilla.butane vanilla.ign; do
  [ ! -e "$alt3/build/nodes/$leftover" ] || fail "a retired node's render survived: build/nodes/$leftover"
done

# A typo in CANARY_NODE must not be a green run that quietly leaves every node on the promoted
# channel with nothing following the canary build. Run the same script against a pins copy whose
# CANARY_NODE matches no node name (separate tree: the script sources configs/pins.env by path).
alt=$work/alt; mkdir -p "$alt/scripts/fleet" "$alt/configs" "$alt/templates"
cp "$CREATE" "$alt/scripts/fleet/20-create-nodes.sh"
cp "$REPO/templates/fleet.ign.butane" "$alt/templates/"
sed 's/^CANARY_NODE=knighted$/CANARY_NODE=knightd/' "$REPO/configs/pins.env" > "$alt/configs/pins.env"
out2=$(HOME="$home" PATH="$bin:$PATH" bash "$alt/scripts/fleet/20-create-nodes.sh" --render-only 2>&1); code2=$?
[ "$code2" -ne 0 ] || fail "CANARY_NODE=knightd left all the nodes on the promoted channel with exit 0"
case "$out2" in *knightd*) ;; (*) fail "the CANARY_NODE failure did not name the value: $out2" ;; esac
[ -s "$work/calls.log" ] && fail "the typo run contacted pve3: $(cat "$work/calls.log")"

echo "OK: --render-only renders all the nodes offline, on the right channel, contacting nothing"
