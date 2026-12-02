# Container images

One image **per server** — `lobby`, `knighted`, `survival`, `neoforge` and `velocity` — built by
GitHub Actions (`.github/workflows/containers.yml`) and pushed to **ghcr.io**. The uCore VMs only
ever pull — they need no build toolchain, no source checkout, and no JDK.

`images.json` is the single source of truth: one entry per server, each declaring the **base** it
is built from (`type`), the version and sha256 pins, and the plugins *that server* carries. The
workflow reads it to build its matrix; edit it and push to bump anything.

| base (`type`) | servers built from it | artifact | why |
|---|---|---|---|
| `papermc` | `knighted` | `paper-26.3-258.jar` | Bukkit/Paper plugin API + OPanel |
| `neoforge` | `neoforge` | installer, resolved at build | modded server; **the loader and Proxy Compatible Forge move together** (below) |
| `velocity` | the proxy VM | `velocity-4.3.1-45.jar` | proxy; Velocity 4 requires Java 25; **the Via* suite lives here, not on a backend** (below) |
| `fabric` | `lobby`, `survival` | installer-resolved | Fabric server + OPanel; loader, libraries and Mojang jar are generated at build |

Two servers of one base are two images: same Dockerfile, same base layers, different plugin stage
and different tag. A mod added to `survival` never reaches `lobby`, and each server is promoted on
its own — which is why the plugin lists are written out in full per server instead of inherited:
the entry *is* what that server runs.

**Version translation is declared once, on the proxy.** ViaVersion, ViaBackwards and ViaRewind ride
in `velocity` and on no backend, so one plugin set translates for every server and no backend's
old-client behaviour drifts from its peers'. `tests/test_manifest.py::test_translation_is_declared_once_in_the_fleet`
keeps it that way. Read the consequence before debugging a refused login: a client that needs
translation reaches a backend only *through* the proxy — an old client hitting a node's own 25565 is
refused, and under `modern` forwarding the proxy itself refuses anything below 1.13
(`docs/spike-notes.md` §30). Hangar publishes one Via jar under both its `PAPER` and `VELOCITY` keys
(same sha256), and its `VELOCITY` version index is the *proxy's* version, so `images.json` keeps the
`PAPER` url and the `mc` of the game, which is also what `scripts/resolve_plugins.py` selects with.

Versions live in `containers/images.json` and are deliberately not repeated here: the table
duplicated them once and went stale the same week the scheme was written.

**One base for every image:** `eclipse-temurin:25-jre-ubi10-minimal` (glibc, 136 MB
compressed), kept current by Adoptium. `fabric` additionally uses the
`25-jdk-ubi10-minimal` variant in its build stage, because the Fabric installer is a
JDK app; nothing from that stage ships.

Why one base, and why this one:

- **glibc, not musl, because of `neoforge`.** It pulls netty's native epoll
  (`linux-x86_64`, glibc-built) and mods can ship glibc natives — and a base shared by
  every image therefore cannot be Alpine.
- **Temurin, not a hand-rolled Debian.** Adoptium publishes `alpine`, `jammy`, `noble`,
  `resolute` and `ubi10-minimal` — there is no Debian family. A `debian:slim` base would
  mean installing the JRE ourselves from a tarball or a second apt repo, i.e. a second
  set of pins for a runtime Adoptium already publishes.
- **No Ubuntu, by policy**, which leaves UBI 10 minimal as the glibc family.
- The three pure-JVM bases (`papermc`, `velocity`, `fabric`) are on UBI for the sake of one
  shared base, not because they need glibc: they would run on Alpine at 78 MB instead of
  136 MB.
- UBI minimal specifics: it has no `util-linux`, so **`/usr/sbin/nologin` does not exist** —
  the service account uses `-s /bin/false`. It also has **no `tini`** (not in the UBI
  repos, no `catatonit` either), so reaping a server's child processes falls to the
  runtime's `--init`, which the fleet always passes.
- Base images are pinned by tag, not digest, so a rebuild can pick up a new base. Pin by
  `@sha256:` if that ever matters.

## Design rules these images follow

1. **Immutable runtime, mutable data.** Server binaries and loaders are baked in;
   worlds, configs, mods, plugins and logs live on the volume at `/data`, bind-mounted
   from a ZFS dataset. Swapping a server version is a new image tag, never an in-place edit.
2. **Every artifact is sha256-pinned** via `ADD --checksum`, where the publisher gives us
   one. A moved or tampered upstream asset fails the build instead of shipping. Paper and
   Velocity are self-verifying: their fill-data object id *is* the file's SHA-256. Plugin
   jars from `images.json` go through a `plugins` build stage instead: `curl`, then
   `sha256sum -c` against the manifest's pin. Only `neoforge` and `fabric` are looser —
   their installer resolves a whole dependency tree at build time, so those pin versions
   only and a rebuild picks up whatever upstream currently serves for that version.
3. **No `latest` tag, and exactly two moving ones.** Every image is tagged with an exact
   version — that is what gets audited. `stable-next` (unreleased: proven on the throwaway proof VM,
   deployed by nothing) and `stable` (the fleet) are the only moving tags; both are retagged onto a
   digest CI already published, never rebuilt, and a deploy tracks `stable` and converges on its
   podman timer.
4. **Runs as uid/gid 1000**, non-root, so the bind-mounted dataset is the only thing it
   can write.
5. **The image owns the plugin names it ships.** `lib/plugin-seed.sh` installs the image's
   plugin jars on the volume at every start and replaces a stale build of one, so a bump PR
   actually reaches the node, and it retires a jar a previous fleet image put there that this
   one no longer bundles. Anything under a name the fleet does not ship is the operator's —
   pin a custom build under its own name and nothing touches it. One exception, in service of
   the same rule: a jar whose bytes are **identical** to a bundled one is removed as a
   duplicate however it is named, so two copies of the same plugin never load. A pinned custom
   build has to be a different build.

## JVM flags

Deliberately minimal, per <https://exa.y2k.diy/garden/jvm-args/>:

```
-Xms<mem> -Xmx<mem> -XX:+UseZGC -XX:+UseCompactObjectHeaders
```

- `-Xms` always equals `-Xmx` (allocation/GC thrashing otherwise).
- ZGC + compact object headers is the whole recommendation for Java 25 / Minecraft 26.1+.
- Explicitly **not** used: `-XX:+AlwaysPreTouch` (only pays off above ~128 GiB),
  `-XX:+DisableExplicitGC` (breaks vanilla's out-of-memory trapdoor),
  `-XX:+ParallelRefProcEnabled` (default since Java 11), any Aikar-style flag set, and
  `-XX:+UnlockExperimentalVMOptions` (nothing here needs it).
- `-XX:+ExitOnOutOfMemoryError` is the one addition, and it is operational rather than a
  tuning flag: an OOM'd server must die so the unit restarts instead of hanging.

Tune the heap with `JAVA_MEMORY` (per server type: `fabric` and `papermc` `2G`, `neoforge` `4G`,
velocity `512M`–`1G`; `scripts/fleet/nodes.py` is where the fleet's values live). Extra flags go in
`JAVA_OPTS`.

## Running one

The fleet runs every image as a **quadlet unit** (`tasks/gameserver.py` writes it from
`scripts/render_quadlet.py`), one per node, under `core`'s user units: `Network=host`,
`AutoUpdate=registry`, the data volume at `/srv/<node>/data`. Start it with
`systemctl --user start <node>.service`; a quadlet unit is generator-owned and transient, so it
is never `enable`d — boot starts come from the unit's own `[Install]` section.

The `podman run` below is for debugging an image by hand, not the fleet path. It blocks the
unit's `ContainerName`, so stop the unit first and remove the container afterwards.

```sh
podman run -d --name knighted-manual --init \
  --network host --memory 4g --stop-timeout 60 \
  -v /srv/<node>/data:/data:Z \
  -e EULA=true -e JAVA_MEMORY=2G \
  ghcr.io/<owner>/pumpkin-fleet/knighted:<version>
```

Notes:

- **Bases are pinned to the newest *released* upstream, and `tests/test_container_bases.py` fails
  otherwise.** Currently `fedora:45` (the `plugins` stage), `python:3.15-alpine`, and
  `eclipse-temurin:25-{jdk,jre}-ubi10-minimal` (Java 25 = current LTS; 26/27 are ~6-month feature
  releases). These stages download from four CDNs and ship jars, so an old distro layer is an
  unpatched CVE surface on every image we publish — `fedora:42` sat here for months after it went
  end of life. Before changing a `FROM`, run `uv run python scripts/check-base-images.py`; it asks
  each project what actually released, because a registry tag is not that answer (Docker Hub serves
  branched Fedora composes — `fedora:46` resolves although 46 is unreleased). Bump the `FROM` and
  `PINNED` in that test in the same commit, then prove with `scripts/fleet/45-prove-release.sh`.
- `--network host` is not optional: a rootless published port does not work on these nodes
  (spike-notes §16), so the server binds its own port on the host.
- `--init` is what reaps the server's child processes: the images have no `tini` (UBI has
  no such package).
- `--stop-timeout 60` gives the server time to save and shut down cleanly on `SIGTERM`.
- `EULA=true` is required for `papermc`, `neoforge` and `fabric`; without it the container
  has no `eula.txt` and the server refuses to start. `velocity` needs no EULA.
- `SERVER_PORT` only drives the healthcheck; the real port comes from each server's config.
- **OPanel is on every game server upstream builds a jar for** — `knighted` installs
  `opanel-paper.jar`, `lobby` and `survival` install `opanel-fabric.jar` (alongside Fabric API and
  LuckPerms, all three seeded into `/data/mods` on a fresh volume or replaced when stale; without
  fabric-api the loader refuses to boot: `Mod 'OPanel' requires any version of fabric-api`).
  Two servers have no jar to install, and `containers/images.json` says so in their `excluded`
  lists so the gap does not read as an oversight: `neoforge` (its manifest, not its filename, is
  what stops it — every NeoForge OPanel build declares a *closed* MC range, `[1.21.5,1.21.9)` in the
  newest, and this node is NeoForge 26.2; `opanel-forge-26.3` is MinecraftForge, not NeoForge) and
  `velocity` (upstream publishes no proxy artifact at all). The filename on these jars is the
  **minimum** game version, so read `unzip -p <jar> META-INF/neoforge.mods.toml` before deciding
  (AGENTS.md).
  Both artifacts are built for MC **26.1** and load on the fleet's 26.3 servers; the manifest
  carries them with `"stale": true`, which is the flag that says "newer than upstream's match".
  The panel serves on **3000** (host networking, no mapping) and `tasks/gameserver.py` opens
  that port from the manifest, so a node that loses the plugin also loses the rule.
  On first boot OPanel writes an **access key at `/data/opanel/INITIAL_ACCESS_KEY.txt`** and
  prints it in the container log: it is the admin credential, it lives on the world disk, and
  it must be deleted after the first login. Until Traefik + authentik sit in front, anyone who
  can reach 3000/tcp on the LAN can use the panel.
- `velocity` listens on **24587**, not upstream's 25565. On a fresh volume the entrypoint seeds
  `velocity.toml` from `default-velocity.toml` — the config the pinned jar itself generated,
  extracted from the jar at build time, because Velocity refuses a `config-version` it does not
  recognise and a committed copy would start drifting the day the jar moves. It then converges
  the five keys the fleet owns (`bind`, `[servers]`, `try`, `online-mode`,
  `player-info-forwarding-mode`) from the `Environment=` lines in the quadlet unit, and nothing
  else: the proxy rewrites its own file on shutdown, so comments and operator edits survive.
  Upstream ships `player-info-forwarding-mode = "NONE"`, so **a proxy that has merely started
  forwards nothing** — "is it up" is not the question, `grep` the file is.
- Every backend server (the `papermc`, `fabric` and `neoforge` bases) sets its own front door from
  `VELOCITY_SECRET` in the unit: `online-mode=false`, BungeeCord forwarding off, and the secret
  written into the file their software owns (`config/paper-global.yml`,
  `config/FabricProxy-Lite.toml`, `config/proxy-compatible-forge.toml`). No secret in the unit
  means the node is not behind the proxy and nothing is touched. Those three files are written by
  the server or the mod, not by us, so on a volume's very first boot they do not exist yet: that
  boot keeps `online-mode=true` (authenticated, unproxied) and the container restarts once into
  the converged config — `containers/lib/proxy-config.sh`, and spike-notes §18 for why the
  alternative is an offline-mode server that accepts any name a client claims.

## Bumping a server

   **A version tag names the image's bytes, not just the server.** When only the Dockerfile or an
   entrypoint changed, the server version is still right and the tag is still taken: carry the
   `-pN` revision (`velocity 4.3.1-45` -> `4.3.1-45-p1`) so CI builds a tag ghcr has never had.
1. Edit the version and sha256 in `images.json`. Only fabric's *server* args carry no sha256
   (the installer resolves the tree); its `plugins` entries carry one each, so a hand-bumped
   plugin version there without its new sha256 fails the build, not the deploy. A changed
   `plugins` list means a new version
   revision: `26.3-258` -> `26.3-258-p1`, because a version tag is never re-pushed. A
   server version change carries the suffix too (`26.4-300` -> `26.4-300-p1`): an image
   that ships plugins always names its plugin revision, which is what makes a promotion
   readable from the tag alone.
2. Open a PR. `scripts/ci_gate.py` refuses a `plugins`/args change that leaves the version
   alone, refuses a `type` with no `containers/<type>/Dockerfile` to build from, and the matrix is
   only the servers whose entry changed — an untouched server is never rebuilt under its own
   published tag.
3. Merge. CI builds `pumpkin-fleet/<server>:<version>` and `:stable-next`. Nothing deploys
   `:stable-next`: `scripts/fleet/45-prove-release.sh` boots it for **every** game server in a VM it
   deletes afterwards, and prints the digest to promote. A `workflow_dispatch` naming that digest moves
   `<server>:stable`, and that server converges on its podman timer. **Channels are per server:**
   promoting `knighted` moves `knighted:stable` and leaves `lobby`, `survival` and `neoforge` wherever
   they were, so a fleet-wide server bump is one dispatch per server.
4. **Rollback is promote-only.** Dispatch again with the older version tag's digest and
   `stable` moves to bytes CI actually published. Never roll back by merging a revert of
   `images.json`: the gate rejects a plugin revision that goes backwards within the same
   server series, because the merge would rebuild `26.3-258-p2` and re-push that tag with a
   new digest — mutating the tag the rollback pointed `stable` at. Reverted content you
   want shipped lands as a new `-pN`.
   **`neoforge` is not a free bump: the loader and Proxy Compatible Forge move together.** The
   proxy is the fleet's front door, and a NeoForge server takes Velocity modern forwarding from
   PCF alone. PCF 1.3.1 covers Minecraft up to 26.2, so `neoforge` is pinned to `26.2.0.95` to
   match it; bumping the loader to 26.3 on its own kills the node at mod construction with
   `NoSuchFieldError: ModConfig$Type COMMON` (spike-notes §20). The entry to change is one commit
   that moves `version`/`NEOFORGE_VERSION`/`NEOFORGE_SHA256` and PCF's `url`/`version`/`sha256`/`mc`
   together, and the test that refuses a loader bump without a PCF bump is
   `tests/test_manifest.py::test_plugins_declare_mc_for_their_image`.
   A **declared downgrade** is the one version move that goes backwards, and the manifest has to
   say so out loud: `"downgrade": "<why>"` next to the version. `scripts/ci_gate.py` refuses
   every other backwards move (rollback is promote-only), accepts this one, and prints
   `note: neoforge: 26.3.0.115 -> 26.2.0.95-p1 (declared downgrade: …)` on every CI run, because
   a green build must not hide a server going back. `neoforge` carries one: its loader is pinned
   to `26.2.0.95` because PCF covers MC 26.2. The key is refused once it stops being true.
5. **Seeding a channel costs no build.** A server whose entry never changes (`velocity`,
   `neoforge`) gets its `stable` by dispatching `image=<server>` + the digest of its published
   version tag: `promote.sh` accepts a digest matching any published tag, so this is a retag, not a
   rebuild. `workflow_dispatch` with only an `image` and no digest is the other lever — it
   forces that server into the matrix even when its entry did not change, for a base Dockerfile fix
   shared by several servers — and it *does* re-publish the version tag with a new digest. That is
   why it is a deliberate human decision and not the seeding path.

A deploy tracks `stable`, so a promote reaches the running fleet on its next podman timer
tick; nothing else about a running server changes until the tag moves.
