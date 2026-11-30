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
PROXY_SERVERS='lobby=10.10.10.54:25565,plugins=10.10.10.55:25565,vanilla=10.10.10.56:25565,neoforge=10.10.10.57:25565'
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
