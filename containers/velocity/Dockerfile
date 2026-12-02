# syntax=docker/dockerfile:1
# Velocity proxy on Eclipse Temurin 25 / UBI 10 minimal (glibc) — one base for
# the whole family (see papermc/Dockerfile for why glibc). Velocity 4 needs Java 25.

# The proxy's own default config, extracted from the jar that will read it. Extracting it here is what
# keeps `config-version` agreeing with the binary: a committed copy of the file drifts the first
# time the proxy is bumped and Velocity then refuses its own config. The base is a python image
# because neither UBI minimal (the runtime) nor fedora (the plugins stage's base) ships python3.
# The URL is the same self-verifying one as below, so the stage reads exactly the bytes the
# runtime stage runs.
FROM docker.io/library/python:3.13-alpine AS proxyconfig
ARG VELOCITY_VERSION
ARG VELOCITY_SHA256
ADD --checksum=sha256:${VELOCITY_SHA256} \
    https://fill-data.papermc.io/v1/objects/${VELOCITY_SHA256}/velocity-${VELOCITY_VERSION}.jar \
    /tmp/velocity.jar
# A jar that stopped shipping the resource fails the build on purpose: a proxy with no default
# config would generate one on the volume that the entrypoint's converge was never checked against.
RUN python3 -c "import zipfile; open('/tmp/default-velocity.toml','wb').write(zipfile.ZipFile('/tmp/velocity.jar').read('default-velocity.toml'))" \
 && test -s /tmp/default-velocity.toml

# The plugins declared in containers/images.json (the Via* suite: version translation lives at the
# front door, once for the whole fleet), fetched in a throwaway stage so the runtime stage stays a
# plain copy. Same stage as the game images, so the same rules apply — see papermc/Dockerfile.
FROM docker.io/library/fedora:42 AS plugins
ARG PLUGIN_TRIPLETS
# An image carrying this stage declares plugins, so an empty arg means the manifest
# and the build disagree — fail rather than ship a proxy with none of them.
RUN set -eu; \
    if [ -z "${PLUGIN_TRIPLETS:-}" ]; then \
      echo "PLUGIN_TRIPLETS is empty but this image declares plugins" >&2; exit 1; \
    fi; \
    mkdir -p /opt/plugins; cd /opt/plugins; \
    set -- ${PLUGIN_TRIPLETS}; \
    while [ "$#" -ge 3 ]; do \
      curl -fsSL "$1" -o "$2"; echo "$3  $2" | sha256sum -c; shift 3; \
    done; \
    [ "$#" -eq 0 ] || { echo "PLUGIN_TRIPLETS is not a list of triples" >&2; exit 1; }
# shortcut: the arg is word-split, so no url or install_as may contain whitespace
# (all four CDNs satisfy); upgrade to a TSV build arg if one ever needs it.

FROM eclipse-temurin:25-jre-ubi10-minimal

ARG VELOCITY_VERSION
ARG VELOCITY_SHA256

ADD --chmod=0644 --checksum=sha256:${VELOCITY_SHA256} \
    https://fill-data.papermc.io/v1/objects/${VELOCITY_SHA256}/velocity-${VELOCITY_VERSION}.jar \
    /opt/velocity.jar

COPY --chown=1000:1000 --from=proxyconfig /tmp/default-velocity.toml /opt/default-velocity.toml
# --chown on every COPY: a `chown -R` after a COPY copies those files up into a new layer instead
# of editing them, so the bundled jars would be in the image twice.
COPY --chown=1000:1000 --from=plugins /opt/plugins /opt/plugins
COPY --chown=1000:1000 containers/lib/plugin-seed.sh /opt/lib/plugin-seed.sh
COPY --chown=1000:1000 containers/lib/proxy-config.sh /opt/lib/proxy-config.sh
COPY containers/velocity/entrypoint.sh /opt/entrypoint.sh
# UBI minimal ships no uid 1000, so it can be claimed directly, and no
# /usr/sbin/nologin either — hence /bin/false.
RUN chmod 0755 /opt/entrypoint.sh \
 && groupadd -g 1000 minecraft \
 && useradd -u 1000 -g 1000 -M -d /data -s /bin/false minecraft \
 && mkdir -p /data \
 && chown 1000:1000 /data

USER 1000:1000
WORKDIR /data
ENV SERVER_PORT=24587
EXPOSE 24587
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s \
  CMD timeout 3 bash -c "</dev/tcp/127.0.0.1/${SERVER_PORT}" || exit 1
ENTRYPOINT ["/opt/entrypoint.sh"]
