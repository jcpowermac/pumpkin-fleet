#!/bin/sh
set -eu
# Converge /data/plugins onto the jars baked into the image before Paper scans it: for a
# plugin name this image ships, the image is authoritative; a jar under any other name is
# the operator's.
. /opt/lib/plugin-seed.sh
seed_plugins /opt/plugins /data/plugins fleet-plugins
# Set this server's front door for Velocity modern forwarding, from VELOCITY_SECRET in the
# quadlet unit: online-mode=false, BungeeCord forwarding off, paper-global.yml carrying the
# secret. With no secret in the unit (a node not in PROXY_NODES) nothing here runs. Paper
# writes paper-global.yml itself, so on a volume's first boot it is not there to hold the
# secret: that boot keeps online-mode=true, and proxy_warmup below restarts the container once
# Paper has written it.
. /opt/lib/proxy-config.sh
converge_backend_frontdoor /data config/paper-global.yml
if [ "${EULA:-false}" = "true" ]; then echo "eula=true" > /data/eula.txt; fi
# Flags follow exa.y2k.diy/garden/jvm-args for Java 25 / Minecraft 26.1+:
# ZGC (sub-ms pauses, scales with heap) and compact object headers. Nothing else.
# Xms and Xmx match to avoid allocation/GC thrashing. ExitOnOutOfMemoryError is an
# operational flag, not a tuning one: a hung OOM'd server must die so the unit restarts.
# Built as arguments rather than run inline, because proxy_warmup may start and stop this same
# server before the real start.
set -- java "-Xms${JAVA_MEMORY:-2G}" "-Xmx${JAVA_MEMORY:-2G}" \
  -XX:+UseZGC -XX:+UseCompactObjectHeaders -XX:+ExitOnOutOfMemoryError \
  ${JAVA_OPTS:-} -jar /opt/paper.jar --nogui
proxy_warmup /data config/paper-global.yml "$@"
exec "$@"
