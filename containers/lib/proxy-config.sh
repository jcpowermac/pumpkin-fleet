# Converge the config files the fleet owns inside a running container, from the Environment=
# lines its quadlet unit carries.
#
# A converge, never a render: Velocity rewrites its own velocity.toml on shutdown (comments
# move, keys reorder) and a Minecraft server rewrites its own config on first save, so the
# software owns its files and the fleet owns five keys in them. That is also why the proxy's
# default config is extracted from the jar at build time instead of being committed here —
# `config-version` has to agree with the binary that refuses a config it does not recognise.
#
# Sourced by the entrypoints, which run `set -eu`: every condition is an `if`, never an
# &&-list that could fail at the end of a loop body. POSIX sh only.
#
# Uses `cp`, `mv`, `rm`, `awk` — all present in the runtime base image
# (eclipse-temurin:25-jre-ubi10-minimal, checked with `podman run --rm <image> command -v awk`
# on 2026-11-30: /usr/bin/awk). Worth knowing because a rebase onto a base without awk would
# not fail loudly: the converge would exit non-zero before the exec, and only the container's
# healthcheck would notice.
#
# seed_velocity_config <default_file> <target_file>
#
# Put the config the shipped jar generated onto a fresh volume. An existing target is never
# touched: the proxy saves its own state into that file and an operator's edits live there, so
# seeding is a create, not an overwrite — the same reasoning as the config symlinks in the
# game images' entrypoints.
seed_velocity_config() {
  default=$1
  target=$2

  if [ -e "$target" ]; then
    return 0
  fi

  # Absent here means the image was built without its proxy config, which the Dockerfile
  # already refuses; if it somehow happens, failing the start beats letting the proxy
  # generate a config nobody can tell was never converged.
  if [ ! -r "$default" ]; then
    echo "velocity: $default is not readable — the image must ship the config its own jar generated" >&2
    return 1
  fi

  cp "$default" "$target"
}

# converge_velocity_toml <toml_file>
#
# The five keys the fleet owns, from the unit's Environment= lines:
#   PROXY_BIND, PROXY_SERVERS (`name=ip:port,name=ip:port`), PROXY_TRY, PROXY_ONLINE_MODE,
#   PROXY_FORWARDING_MODE.
# Everything else in the file stays upstream's, comments included. `try` is rewritten as part
# of the [servers] body because in this file's shape it lives inside that section.
converge_velocity_toml() {
  toml=$1

  if [ ! -r "$toml" ]; then
    echo "velocity: $toml is not readable — nothing to converge" >&2
    return 1
  fi

  # Same directory, so the mv below is atomic and cannot cross a filesystem.
  tmp="$toml.proxy-tmp"
  if ! awk -v a_bind="$PROXY_BIND" -v a_servers="$PROXY_SERVERS" -v a_try="$PROXY_TRY" \
    -v a_online="$PROXY_ONLINE_MODE" -v a_fwd="$PROXY_FORWARDING_MODE" '
function emitbody (   i, n, part, name, parts) {
  printf "\n# The backends, from PROXY_SERVERS in the quadlet unit.\n"
  n = split(a_servers, parts, ",")
  for (i = 1; i <= n; i++) {
    part = parts[i]
    if (part == "") {
      continue
    }
    name = part
    sub(/=.*/, "", name)
    printf "%s = \"%s\"\n", name, substr(part, length(name) + 2)
  }
  printf "\n# In what order we should try servers when a player logs in (PROXY_TRY).\n"
  printf "try = [\"%s\"]\n", a_try
}
BEGIN {
  if (a_servers == "") {
    print "velocity: PROXY_SERVERS is empty — refusing to write a proxy with no backends" > "/dev/stderr"
    bad = 1
    exit 1
  }
}
/^\[/ {
  print
  if ($0 == "[servers]") {
    emitbody()
    skip = 1
    sawservers = 1
  } else if ($0 == "[forced-hosts]") {
    # Velocity 4 will not start over a forced host naming a backend that does not exist, and the
    # config it ships names examples. This fleet has no DNS names in front of the proxy, so the
    # section is emptied rather than left as shipped — and emptied on every boot, because the
    # shipped example survives in any velocity.toml written before this ran.
    print "# None on purpose: the fleet routes with /server, and a forced host naming a"
    print "# backend that does not exist stops Velocity from starting at all."
    skip = 1
  } else {
    skip = 0
  }
  next
}
skip { next }
/^bind =/ { print "bind = \"" a_bind "\""; next }
/^online-mode =/ { print "online-mode = " a_online; next }
/^player-info-forwarding-mode =/ { print "player-info-forwarding-mode = \"" a_fwd "\""; next }
{ print }
END {
  # A Velocity that stops shipping the section would otherwise silently lose the backends.
  if (!bad && !sawservers) {
    print "\n[servers]"
    emitbody()
  }
}' "$toml" > "$tmp"; then
    rm -f "$tmp"
    return 1
  fi

  mv "$tmp" "$toml"
}

# The three helpers below are internal to this file (hence the leading underscore): a lib
# sourced by an entrypoint shares that shell's namespace, and `set` or `write` would be a
# collision waiting to happen.

# _props_set <file> <key> <value> — a java .properties file: flat, key at column 0.
_props_set() {
  file=$1
  key=$2
  val=$3
  tmp="$file.proxy-tmp"
  if ! awk -v key="$key" -v val="$val" '
/^#/ { print; next }
index($0, key "=") == 1 { print key "=" val; found = 1; next }
{ print }
END { if (!found) print key "=" val }
' "$file" > "$tmp"; then
    rm -f "$tmp"
    return 1
  fi
  mv "$tmp" "$file"
}

# _yaml_set <file> <block> <key> <value> — rewrite one key inside a YAML block, keeping the
# file's own indentation and comments. The block is matched by its own header line and ends at
# the next line indented no deeper than that header, so a same-named key elsewhere in a big
# generated file (paper-global.yml has several `enabled`s in the making) is never touched.
# Keys the block does not carry are not added: a server's config reader is entitled to be
# strict about keys it did not write.
_yaml_set() {
  file=$1
  block=$2
  key=$3
  val=$4
  tmp="$file.proxy-tmp"
  if ! awk -v block="$block" -v key="$key" -v val="$val" '
function ind(s) { match(s, /^[ \t]*/); return RLENGTH }
BEGIN { inb = 0; stop = -1 }
{
  if (inb && $0 !~ /^[ \t]*(#|$)/ && ind($0) <= stop) { inb = 0 }
  if (!inb && $0 ~ ("^[ \t]*" block ":[ \t]*$")) { print; inb = 1; stop = ind($0); next }
  if (inb && $0 ~ ("^[ \t]*" key ":[ \t]")) { print substr($0, 1, index($0, ":")) " " val; next }
  print
}
' "$file" > "$tmp"; then
    rm -f "$tmp"
    return 1
  fi
  mv "$tmp" "$file"
}

# _toml_set <file> <key> <value> — rewrite one TOML string key, at any indentation, in either
# spelling a generator may pick: `secret = ""` (FabricProxy-Lite) or the quoted dotted form
# `"forwarding.secret" = ""` (Proxy Compatible Forge, via night-config). The key text and the
# leading whitespace are preserved; only the value is rewritten, as a quoted string.
_toml_set() {
  file=$1
  key=$2
  val=$3
  tmp="$file.proxy-tmp"
  if ! awk -v key="$key" -v val="$val" '
BEGIN { n = split(key, parts, "."); leaf = parts[n] }
{
  eq = index($0, "=")
  if (eq > 0) {
    k = substr($0, 1, eq - 1)
    gsub(/[ \t"]/, "", k)
    if (k == key || k == leaf) { print substr($0, 1, eq) " \"" val "\""; next }
  }
  print
}
' "$file" > "$tmp"; then
    rm -f "$tmp"
    return 1
  fi
  mv "$tmp" "$file"
}

# converge_backend_frontdoor <data_dir>
#
# What makes a backend refuse a login that the proxy did not sign, from VELOCITY_SECRET (and
# PROXY_ONLINE_MODE, which the backend must mirror because it describes *the proxy's* auth
# mode). No secret in the unit means this node is not behind the proxy, and nothing here runs:
# an unlisted node keeps the config its operator and its own server left behind, which is what
# keeps the cutover per-node.
#
# Only server.properties may be created here. Every other file is generated by the software
# that reads it — pre-creating an empty config/ file is the parse-error trap the game
# entrypoints document.
#
# <owned_config> is that software's own file, relative to <data>: config/paper-global.yml, or
# config/FabricProxy-Lite.toml, or config/proxy-compatible-forge.toml. It is a required
# argument because of what a fresh volume looks like: the server or mod only writes that file
# once it has run, so on a proxied node's very first boot there is nothing here to put the
# secret in — and a backend with online-mode=false and no forwarding configured accepts any
# name a client claims, which is the impersonation hole every other part of this plan exists to
# close. So on that first boot online-mode stays TRUE: logins are authenticated by Mojang
# instead of by a secret that does not exist yet, the boot is safe if not yet proxied, and
# proxy_warmup below restarts the container so the second boot is the converged one.
converge_backend_frontdoor() {
  data=$1
  owned=${2:-}

  if [ -z "$owned" ]; then
    # Not "default to the old behaviour": a backend whose owned config nobody named is a
    # backend whose first-boot safety nobody thought about.
    echo "converge_backend_frontdoor: the software-owned config path is required (second argument)" >&2
    return 1
  fi

  if [ -z "${VELOCITY_SECRET:-}" ]; then
    return 0
  fi
  # PROXY_ONLINE_MODE is unset only if a unit was written by hand; true is what velocity.toml
  # ships, so that is the value a backend must mirror.
  online=${PROXY_ONLINE_MODE:-true}

  first_boot=0
  if [ ! -f "$data/$owned" ]; then
    first_boot=1
    echo "velocity: $data/$owned does not exist yet — the server writes it on its first boot, so" \
      "this boot keeps online-mode=true rather than accepting any name a client claims" >&2
  fi

  mode=false
  if [ "$first_boot" = 1 ]; then
    mode=true
  fi
  props="$data/server.properties"
  if [ -f "$props" ]; then
    _props_set "$props" online-mode "$mode"
  else
    printf 'online-mode=%s\n' "$mode" > "$props"
  fi

  # BungeeCord forwarding is a different (and unauthenticated) protocol; having it on alongside
  # modern forwarding is how a node ends up accepting both.
  if [ -f "$data/spigot.yml" ]; then
    _yaml_set "$data/spigot.yml" settings bungeecord false
  fi

  paper="$data/config/paper-global.yml"
  if [ -f "$paper" ]; then
    _yaml_set "$paper" velocity enabled true
    _yaml_set "$paper" velocity online-mode "$online"
    _yaml_set "$paper" velocity secret "'$VELOCITY_SECRET'"
  fi

  fpl="$data/config/FabricProxy-Lite.toml"
  if [ -f "$fpl" ]; then
    _toml_set "$fpl" secret "$VELOCITY_SECRET"
  fi

  pcf="$data/config/proxy-compatible-forge.toml"
  if [ -f "$pcf" ]; then
    _toml_set "$pcf" forwarding.secret "$VELOCITY_SECRET"
  fi
}

# proxy_warmup <data_dir> <owned_config> <server command...>
#
# Turn the safe-but-unproxied first boot above into a converged one: start the server, let it
# write the config file it owns, stop it as soon as that file exists, and exit 75 so the unit's
# `Restart=always` brings it back a few seconds later — now with somewhere to put the secret.
# Doing nothing instead would leave the node running its first boot's settings indefinitely:
# online-mode=true behind a proxy that signs every login, which looks healthy from the outside
# and rejects every player.
#
# The command is stopped with SIGTERM, which is also how the unit stops it: a vanilla server
# shuts down cleanly and flushes the configs it writes at shutdown. `sleep` and `kill` are
# shell builtins or coreutils, both present in the runtime base image.
proxy_warmup() {
  data=$1
  owned=$2
  shift 2

  if [ -z "${VELOCITY_SECRET:-}" ] || [ -f "$data/$owned" ]; then
    return 0
  fi

  echo "velocity: first boot of a proxied volume — starting the server once so it writes $owned" >&2
  "$@" &
  server=$!
  waited=0
  limit=${SERVER_WARMUP_TIMEOUT:-240}
  while [ "$waited" -lt "$limit" ]; do
    if [ -f "$data/$owned" ] || ! kill -0 "$server" 2>/dev/null; then
      break
    fi
    sleep 1
    waited=$((waited + 1))
  done

  # Every one of these can legitimately fail (the server exited on its own, it is already
  # gone), and the entrypoints run under `set -e`, so each is disarmed.
  stopped=0
  while [ "$stopped" -lt 30 ] && kill -0 "$server" 2>/dev/null; do
    if [ "$stopped" = 0 ]; then
      kill -TERM "$server" 2>/dev/null || :
    fi
    sleep 1
    stopped=$((stopped + 1))
  done
  kill -KILL "$server" 2>/dev/null || :
  wait "$server" 2>/dev/null || :

  if [ ! -f "$data/$owned" ]; then
    # The server died (or never writes this file — e.g. the mod was removed). Start it the
    # normal way and stay authenticated: a node that refuses players is a bug, one that
    # admits impostors is an incident.
    echo "velocity: the server exited without writing $owned — starting it normally, online-mode stays true" >&2
    return 0
  fi
  exit 75
}
