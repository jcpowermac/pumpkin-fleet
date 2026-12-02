#!/bin/sh
set -eu

# Give a fresh volume the config the shipped jar generated, then set the keys the fleet owns
# (bind, [servers], try, forwarding mode, online-mode) from this container's Environment= lines.
# Converged on every start rather than rendered once, because Velocity rewrites this file itself
# on shutdown — see containers/lib/proxy-config.sh.
. /opt/lib/proxy-config.sh
seed_velocity_config /opt/default-velocity.toml /data/velocity.toml
converge_velocity_toml /data/velocity.toml

# The proxy's plugins are baked into the image and Velocity loads them from the volume, so they are
# converged there on every start — same contract as the game images, and the same reason a plugin
# bump reaches a live volume (containers/lib/plugin-seed.sh).
. /opt/lib/plugin-seed.sh
seed_plugins /opt/plugins /data/plugins fleet-plugins

# Same GC rationale as the game images (exa.y2k.diy/garden/jvm-args): ZGC for
# low pause times. A proxy holds no world data, so the heap stays small.
exec java "-Xms${JAVA_MEMORY:-512M}" "-Xmx${JAVA_MEMORY:-1G}" \
  -XX:+UseZGC -XX:+UseCompactObjectHeaders -XX:+ExitOnOutOfMemoryError \
  ${JAVA_OPTS:-} -jar /opt/velocity.jar
