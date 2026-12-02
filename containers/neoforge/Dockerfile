# syntax=docker/dockerfile:1
# NeoForge server on Eclipse Temurin 25 / UBI 10 minimal (glibc).
#
# glibc, not Alpine: NeoForge pulls netty's native epoll (linux-x86_64, glibc-built)
# and mods can ship glibc natives. Temurin has no Debian variant.
#
# The installer is run at build time so the runtime image needs no network and the
# resolved library set is frozen into the image. NeoForge's generated unix_args.txt
# uses paths relative to its install root, so the server must run with that as cwd;
# the writable paths are symlinked onto the volume by the entrypoint.
FROM eclipse-temurin:25-jre-ubi10-minimal AS install

ARG NEOFORGE_VERSION
ARG NEOFORGE_SHA256

ADD --checksum=sha256:${NEOFORGE_SHA256} \
    https://maven.neoforged.net/releases/net/neoforged/neoforge/${NEOFORGE_VERSION}/neoforge-${NEOFORGE_VERSION}-installer.jar \
    /tmp/installer.jar

RUN mkdir -p /opt/neoforge \
 && java -jar /tmp/installer.jar --installServer /opt/neoforge \
 && rm -f /tmp/installer.jar


# The mods declared in containers/images.json (Proxy Compatible Forge, for Velocity modern
# forwarding), fetched in a throwaway stage: a NeoForge node behind the proxy is unreachable
# without it, so it is as much build input as the loader. CI passes them as one flat list of
# `url install_as sha256` triples.
FROM docker.io/library/fedora:45 AS plugins
ARG PLUGIN_TRIPLETS
# An image carrying this stage declares plugins, so an empty arg means the manifest
# and the build disagree — fail rather than ship a server with none of them.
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

ARG NEOFORGE_VERSION
ENV NEOFORGE_VERSION=${NEOFORGE_VERSION}

# --chown on the COPY: a `chown -R` afterwards copies the loader tree up into a second layer
# rather than editing it in place, so the image would carry it twice.
COPY --chown=1000:1000 --from=install /opt/neoforge /opt/neoforge
# /opt/plugins -> /opt/bundled-mods: the loader looks in mods/, and the entrypoint
# seeds from there into /data/mods.
COPY --chown=1000:1000 --from=plugins /opt/plugins /opt/bundled-mods
# The seed helper that converges /data/mods onto /opt/bundled-mods: the entrypoint sources it,
# so without this COPY the container dies on line 31 of its own entrypoint — `bash -n` and a
# resolver test both pass, only a real boot sees it (tests/test_container_libs.py).
COPY --chown=1000:1000 containers/lib/plugin-seed.sh /opt/lib/plugin-seed.sh
# The front-door converge (Velocity forwarding): same lib for every backend image.
COPY --chown=1000:1000 containers/lib/proxy-config.sh /opt/lib/proxy-config.sh
COPY containers/neoforge/entrypoint.sh /opt/entrypoint.sh

# UBI minimal ships no uid 1000, so it can be claimed directly.
RUN chmod 0755 /opt/entrypoint.sh \
 && groupadd -g 1000 minecraft \
 && useradd -u 1000 -g 1000 -M -d /data -s /bin/false minecraft \
 && mkdir -p /data \
 && chown 1000:1000 /data

USER 1000:1000
WORKDIR /data
ENV SERVER_PORT=25565
EXPOSE 25565
HEALTHCHECK --interval=30s --timeout=5s --start-period=180s \
  CMD timeout 3 bash -c "</dev/tcp/127.0.0.1/${SERVER_PORT}" || exit 1
ENTRYPOINT ["/opt/entrypoint.sh"]
