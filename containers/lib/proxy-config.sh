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
