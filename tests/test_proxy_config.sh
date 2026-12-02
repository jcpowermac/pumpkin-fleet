#!/usr/bin/env bash
# containers/lib/proxy-config.sh is the converge rule the proxy entrypoint runs on every
# start. It is a converge and not a render because Velocity rewrites its own velocity.toml on
# shutdown (comments move), so the fleet owns five keys and nothing else. The cases below are
# the ones a live proxy depends on: a fresh volume is seeded from the config the jar shipped,
# an existing file is never re-seeded, the five keys converge, the sample servers are gone, the
# shipped "NONE" forwarding really becomes "modern", config-version survives, and a second
# converge is a no-op.

set -u

REPO=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
LIB=$REPO/containers/lib/proxy-config.sh
if [ ! -r "$LIB" ]; then
  echo "FAIL: $LIB is not readable"
  exit 1
fi
. "$LIB"

DEFAULT=$REPO/tests/fixtures/default-velocity.toml
if [ ! -r "$DEFAULT" ]; then
  echo "FAIL: $DEFAULT is not readable (it is extracted from the pinned proxy jar)"
  exit 1
fi

fail() { echo "FAIL: $1"; exit 1; }
has() { grep -qF -- "$2" "$1" || fail "$3"; }
hasnt() { grep -qF -- "$2" "$1" && fail "$3" || :; }

work=$(mktemp -d) || exit 1
trap 'rm -rf "$work"' EXIT

# The Environment= lines the quadlet unit renders (scripts/render_quadlet.py, tasks/proxy.py).
PROXY_BIND=0.0.0.0:24587
PROXY_SERVERS='lobby=10.10.10.54:25565,knighted=10.10.10.55:25565,survival=10.10.10.56:25565,neoforge=10.10.10.57:25565'
PROXY_TRY=lobby
PROXY_ONLINE_MODE=true
PROXY_FORWARDING_MODE=modern
export PROXY_BIND PROXY_SERVERS PROXY_TRY PROXY_ONLINE_MODE PROXY_FORWARDING_MODE

# What the pinned jar really ships. The whole point of the next two assertions is that the
# converge then *changes* something: a proxy left at the shipped default forwards nothing.
has "$DEFAULT" 'player-info-forwarding-mode = "NONE"' "fixture_not_the_shipped_default: the fixture no longer ships forwarding NONE, so this test proves nothing"
has "$DEFAULT" 'config-version = "2.9"' "fixture_not_the_shipped_default: the fixture is not the 4.3.1-45 default config"

# Seed: absent target gets the shipped config, an existing one is never touched.
fresh=$work/fresh.toml
seed_velocity_config "$DEFAULT" "$fresh"
same_file() { cmp -s "$1" "$2" || fail "$3"; }
same_file "$DEFAULT" "$fresh" "seed_absent: a seeded file is not a copy of the shipped default"

kept=$work/kept.toml
printf 'bind = "1.2.3.4:1"\n' > "$kept"
cp "$kept" "$work/kept-before"
seed_velocity_config "$DEFAULT" "$kept"
same_file "$kept" "$work/kept.toml" "seed_present: an existing velocity.toml was overwritten"
hasnt "$kept" 'config-version' "seed_present: an existing velocity.toml was replaced"

# Converge the five keys the fleet owns.
toml=$work/velocity.toml
seed_velocity_config "$DEFAULT" "$toml"
# The entrypoints run `set -eu`, so the converge runs under it here too.
( set -eu; converge_velocity_toml "$toml" )

has "$toml" 'bind = "0.0.0.0:24587"' "converge_bind: bind was not set from PROXY_BIND"
hasnt "$toml" 'bind = "0.0.0.0:25565"' "converge_bind: the shipped bind port survived"
has "$toml" 'lobby = "10.10.10.54:25565"' "converge_servers: the lobby entry from PROXY_SERVERS is missing"
hasnt "$toml" 'factions = "127.0.0.1:30067"' "converge_servers: the sample factions entry survived"
hasnt "$toml" 'minigames = "127.0.0.1:30068"' "converge_servers: the sample minigames entry survived"
# Velocity 4 refuses to boot at all over a forced host naming a backend it does not have, and
# the config it ships names examples. The fleet has no DNS names in front of the proxy.
hasnt "$toml" 'example.com' "converge_forced_hosts: a forced host from the shipped default survived — that alone stops the proxy from starting"
has "$toml" '[forced-hosts]' "converge_forced_hosts: the section disappeared instead of being emptied"
has "$toml" 'try = ["lobby"]' "converge_try: try was not rewritten from PROXY_TRY"
has "$toml" 'player-info-forwarding-mode = "modern"' "converge_forwarding: forwarding is not modern — every player would get an offline UUID"
hasnt "$toml" 'player-info-forwarding-mode = "NONE"' "converge_forwarding: the shipped NONE survived"
has "$toml" 'online-mode = true' "converge_online_mode: online-mode was not set from PROXY_ONLINE_MODE"
has "$toml" 'config-version = "2.9"' "converge_config_version: config-version was touched — it must match the jar"
# Keys the fleet does not own stay upstream's, comments included.
has "$toml" 'forwarding-secret-file = "forwarding.secret"' "untouched: a key the fleet does not own was removed"

# Velocity normalises its own config on shutdown, so the converge must land the same bytes
# whether it runs on the shipped file or on one the proxy has already rewritten.
once=$work/after-one.toml
cp "$toml" "$once"
( set -eu; converge_velocity_toml "$toml" )
same_file "$once" "$toml" "idempotent: a second converge changed the file"

echo "OK: proxy-config.sh seeds velocity.toml from the jar's own default and converges the fleet's keys"

# --- Backend front door (Paper, Fabric, NeoForge) ----------------------------------------
#
# The files below are the shapes the servers generate themselves; the fleet only ever edits
# the keys that make a backend refuse a login that Velocity did not sign. A brand-new volume
# has none of them yet (they appear on the server's first save), which is why server.properties
# is the one file this converge is allowed to create — see the lib's comment.
BE_SECRET=cafebabedeadbeef
mk_backend() {
  root=$1
  mkdir -p "$root/config"
  printf 'online-mode=true\nmotd=hi\n' > "$root/server.properties"
  printf 'proxies:\n  velocity:\n    enabled: false\n    online-mode: false\n    secret: \x27\x27\n' > "$root/config/paper-global.yml"
  printf 'hackOnlineMode = true\nsecret = ""\n' > "$root/config/FabricProxy-Lite.toml"
  printf 'settings:\n  bungeecord: true\n  save-user-cache-on-stop-only: false\n' > "$root/spigot.yml"
  printf '[forwarding]\nenabled = true\nmode = "MODERN"\nsecret = ""\n' > "$root/config/proxy-compatible-forge.toml"
}
snapshot() { for f in server.properties config/paper-global.yml config/FabricProxy-Lite.toml spigot.yml config/proxy-compatible-forge.toml; do cat "$1/$f"; printf '\n'; done; }

# With no secret in the unit, nothing about a node changes: that is what makes the cutover
# per-node, and it is why an unlisted node keeps whatever the operator last put in its config.
before=$work/no-secret
mk_backend "$before"
before_snap=$work/no-secret.snap
snapshot "$before" > "$before_snap"
( set -eu; unset VELOCITY_SECRET; converge_backend_frontdoor "$before" config/paper-global.yml )
snapshot "$before" > "$work/no-secret.after"
same_file "$before_snap" "$work/no-secret.after" "no_secret: an unproxied node's config was rewritten"
( set -eu; VELOCITY_SECRET=; converge_backend_frontdoor "$before" config/paper-global.yml )
snapshot "$before" > "$work/no-secret.after2"
same_file "$before_snap" "$work/no-secret.after2" "empty_secret: an unproxied node's config was rewritten"

# With a secret, all five files converge.
PROXY_ONLINE_MODE=true
export PROXY_ONLINE_MODE
be=$work/backend
mk_backend "$be"
( set -eu; VELOCITY_SECRET=$BE_SECRET converge_backend_frontdoor "$be" config/paper-global.yml )

has "$be/server.properties" 'online-mode=false' "frontdoor_online_mode: server.properties still authenticates players itself"
has "$be/server.properties" 'motd=hi' "frontdoor_online_mode: a key the fleet does not own was lost"
has "$be/config/paper-global.yml" 'enabled: true' "paper_enabled: proxies.velocity.enabled was not turned on"
has "$be/config/paper-global.yml" "secret: '$BE_SECRET'" "paper_secret: proxies.velocity.secret did not reach the file"
has "$be/config/paper-global.yml" 'online-mode: true' "paper_online_mode: proxies.velocity.online-mode must mirror velocity.toml, not the backend's own false"
has "$be/spigot.yml" 'bungeecord: false' "spigot_bungeecord: settings.bungeecord is still on"
has "$be/spigot.yml" 'save-user-cache-on-stop-only: false' "spigot_bungeecord: a key the fleet does not own was lost"
has "$be/config/FabricProxy-Lite.toml" "secret = \"$BE_SECRET\"" "fabricproxy_secret: the mod's secret was not written"
has "$be/config/proxy-compatible-forge.toml" "secret = \"$BE_SECRET\"" "pcf_secret: the mod's secret was not written"
has "$be/config/proxy-compatible-forge.toml" 'mode = "MODERN"' "pcf_mode: the mod's forwarding mode was touched"
# A symlink the entrypoint made, or a plain file: either way it must not become a directory.
if [ ! -f "$be/server.properties" ]; then
  fail "types: server.properties stopped being a file"
fi
if [ ! -d "$be/config" ]; then
  fail "types: config/ stopped being a directory"
fi
for f in config/paper-global.yml config/FabricProxy-Lite.toml config/proxy-compatible-forge.toml spigot.yml; do
  if [ ! -f "$be/$f" ]; then
    fail "types: $f stopped being a file"
  fi
done

# night-config writes PCF's dotted keys quoted; both spellings have to converge.
quoted=$work/pcf-quoted
mkdir -p "$quoted/config"
printf '"forwarding.enabled" = true\n"forwarding.mode" = "MODERN"\n"forwarding.secret" = ""\n' > "$quoted/config/proxy-compatible-forge.toml"
( set -eu; VELOCITY_SECRET=$BE_SECRET converge_backend_frontdoor "$quoted" config/proxy-compatible-forge.toml )
has "$quoted/config/proxy-compatible-forge.toml" "\"forwarding.secret\" = \"$BE_SECRET\"" "pcf_secret_quoted: the quoted dotted key form did not converge"
has "$quoted/config/proxy-compatible-forge.toml" '"forwarding.mode" = "MODERN"' "pcf_secret_quoted: a key the fleet does not own was lost"

# A volume that has never saved has no config files; creating them is the parse-error trap the
# game entrypoints document, so only server.properties may appear — and on that first boot the
# file that would carry the secret is not there to carry it, so online-mode stays TRUE.
empty=$work/empty-volume
mkdir -p "$empty"
( set -eu; VELOCITY_SECRET=$BE_SECRET converge_backend_frontdoor "$empty" config/paper-global.yml ) 2>"$empty.err"
has "$empty/server.properties" 'online-mode=true' "empty_volume: a first boot flipped online-mode false with no forwarding configured"
has "$empty.err" 'does not exist yet' "empty_volume: the safe first boot happened silently"
if [ -e "$empty/config" ] || [ -e "$empty/spigot.yml" ]; then
  fail "empty_volume: a config file the server has not generated yet was pre-created"
fi

# Forgetting the owned-config argument is a bug in an entrypoint, and guessing here would guess
# in the unsafe direction.
( set -eu; VELOCITY_SECRET=$BE_SECRET converge_backend_frontdoor "$work/empty-volume" ) 2>"$work/noarg.err" \
  && fail "missing_arg: a converge with no owned-config argument was accepted"
has "$work/noarg.err" 'config path is required' "missing_arg: the refusal said nothing useful"

# proxy_warmup: the first boot's other half. Start the server, stop it as soon as it has
# written its own config, and exit 75 so Restart=always brings it back converged.
wu=$work/warmup
mkdir -p "$wu/config"
printf 'online-mode=true\n' > "$wu/server.properties"
cat > "$wu/fake-server" <<FS
#!/bin/sh
# A server that takes a moment and then writes the config the fleet cannot write for it.
: > "$wu/started"
sleep 2
printf 'proxies:\n  velocity:\n    enabled: false\n    secret: \\x27\\x27\n' > "$wu/config/paper-global.yml"
sleep 30
FS
chmod +x "$wu/fake-server"
( set -eu; VELOCITY_SECRET=$BE_SECRET SERVER_WARMUP_TIMEOUT=60 proxy_warmup "$wu" config/paper-global.yml "$wu/fake-server" ) 2>"$wu.err"
rc=$?
[ "$rc" = 75 ] || fail "warmup: expected exit 75 to hand the container to its restart policy, got $rc"
if [ ! -e "$wu/started" ]; then
  fail "warmup: the server was never started"
fi
if pgrep -f "$wu/fake-server" >/dev/null 2>&1; then
  fail "warmup: the warm-up server is still running after the restart"
fi
# And the next boot really does converge: the file now exists, so the same converge that
# declined to flip online-mode now sets it false and puts the secret in Paper's file.
( set -eu; VELOCITY_SECRET=$BE_SECRET converge_backend_frontdoor "$wu" config/paper-global.yml )
has "$wu/server.properties" 'online-mode=false' "warmup: the second boot did not close the front door"
has "$wu/config/paper-global.yml" "secret: '$BE_SECRET'" "warmup: the second boot did not write the secret"

# No secret, no warm-up: an unproxied node boots exactly once, as it did before this existed.
wu2=$work/warmup-unproxied
mkdir -p "$wu2/config"
( set -eu; unset VELOCITY_SECRET; proxy_warmup "$wu2" config/paper-global.yml touch "$wu2/ran" ) \
  || fail "warmup_unproxied: a node with no secret must not be warm-booted"
if [ -e "$wu2/ran" ]; then
  fail "warmup_unproxied: the server was started for a node the fleet does not proxy"
fi

# A server that dies without writing its config must NOT become a restart loop: warmup gives up
# and lets the normal start happen, still authenticated.
wu3=$work/warmup-dead
mkdir -p "$wu3/config"
( set -eu; VELOCITY_SECRET=$BE_SECRET SERVER_WARMUP_TIMEOUT=5 proxy_warmup "$wu3" config/x.toml sh -c 'exit 3' ) \
  2>"$wu3.err" || fail "warmup_dead: a server that never writes its config was treated as a failure"
has "$wu3.err" 'without writing' "warmup_dead: giving up happened silently"

# The converge runs on every start, so a second pass must be a no-op.
be_once=$work/backend-once
cp -a "$be" "$be_once"
( set -eu; VELOCITY_SECRET=$BE_SECRET converge_backend_frontdoor "$be" config/paper-global.yml )
same_file "$be_once/server.properties" "$be/server.properties" "idempotent_backend: server.properties changed on a second converge"
same_file "$be_once/config/paper-global.yml" "$be/config/paper-global.yml" "idempotent_backend: paper-global.yml changed on a second converge"
same_file "$be_once/config/proxy-compatible-forge.toml" "$be/config/proxy-compatible-forge.toml" "idempotent_backend: proxy-compatible-forge.toml changed on a second converge"

echo "OK: proxy-config.sh sets a backend front door, keeps a first boot authenticated, and warms a fresh volume into a converged one"
