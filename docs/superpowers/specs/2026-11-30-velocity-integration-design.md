# Velocity integration design

**Date:** 2026-11-30 · **Status:** awaiting approval · **Plan:** `docs/superpowers/plans/2026-11-30-velocity-integration.md`

## Intent

Wire the fleet's Minecraft servers behind Velocity so players reach them through one address,
players keep their real IP/UUID/skin through the proxy, and nobody can bypass the proxy and
log in as someone else. Today nothing in the repo does any of this: Velocity is an image with
no configuration automation, and no backend knows the proxy exists.

**Why now:** `VMID_VELOCITY=205` / `IP_VELOCITY=10.10.10.52` have been reserved in
`configs/pins.env` since the fleet design, `docs/operations.md` still marks 205 *not built
yet*, and the only Velocity steps in `docs/plan.md` (Task 5, Task 7 Step 6) are hand edits of
`velocity.toml` on the legacy LXC 101 — which AGENTS.md now forbids touching.

**Update after the first draft:** the NeoForge question was researched to the source (§What the
source says) — it does work, through Proxy Compatible Forge, and the only obstacle is a version.
Network protection (firewall/NAT) and the deployment schedule are jcallen's, not this plan's.

## What exists today (verified 2026-11-30)

| Thing | State |
|---|---|
| `containers/velocity/` | Image builds (`4.3.1-45`). `entrypoint.sh` is `exec java … -jar /opt/velocity.jar` — no config, no secret. |
| `velocity.toml` | Never written by anything. The proxy would generate upstream defaults, i.e. **bind `25565`**, while `containers/velocity/Dockerfile` sets `SERVER_PORT=24587` and healthchecks 24587 → the container would sit permanently unhealthy. `containers/README.md:126` ("listens on 24587 by design") is currently false. |
| Forwarding | `grep -ri forwarding` finds nothing in the fleet code: no `forwarding.secret`, no `player-info-forwarding-mode`, no backend secret. |
| Backends | `vanilla` `/srv/vanilla/data/server.properties`: `online-mode=true`, `white-list=true`, `server-port=25565`. No `paper-global.yml` velocity block, no FabricProxy-Lite. |
| VM 205 | `qm list` on pve3 shows 190, 201–204 only. `inventory/hosts.py` has `velocity` commented out; `WORKLOADS` in `tasks/gameserver.py` has no proxy; `20-create-nodes.sh`'s `NODES` has only 201–204. |
| Registry | `ghcr.io/…/velocity` serves only `4.3.1-45` — no `stable`, no `stable-next`, so a quadlet unit following a channel has nothing to follow. |
| Live blockers to a full cutover | `lobby` still runs the retired `pumpkin:0.2.2-26.3-26.60` image; `plugins` and `neoforge` have **no running container**; `vanilla` runs `fabric:26.3-0.20.1` (not the current `-p1`); no `pool/mcdata/*` zvols exist yet, so `/srv/<node>/data` is not a mountpoint anywhere. |

## Docs this rests on

- [Getting started](https://docs.papermc.io/velocity/getting-started/) — `velocity.toml` `[servers]` (name = `ip:port`) and the special `try` list; backends set `online-mode=false`.
- [Security](https://docs.papermc.io/velocity/security/) — offline-mode backends mean *anyone can impersonate anyone*; the project **strongly recommends a firewall**, and lists modern forwarding as a second layer. `server-ip=127.0.0.1` binding is only valid when the proxy shares the machine — it does not here (proxy is its own VM).
- [Tuning](https://docs.papermc.io/velocity/tuning/) — heap ≈ 512 MB/500 players + ~1 GB; in a container **do not give the whole allocation to the heap — half is safe**; host RAM ≈ 2×heap + 2 GB; prefer cores over clock; ZGC is documented as acceptable ("use with caution", Java 15+), G1 is the default recommendation.
- [Player information forwarding](https://docs.papermc.io/velocity/player-information-forwarding/) — modern forwarding: `player-info-forwarding-mode = "modern"` on the proxy; on Paper `online-mode=false`, `spigot.yml settings.bungeecord=false`, and `config/paper-global.yml` `proxies.velocity.enabled=true` + `proxies.velocity.secret` matching `forwarding.secret` + `proxies.velocity.online-mode` matching **velocity.toml's** `online-mode`; on Fabric, the FabricProxy-Lite mod with `secret` in `config/FabricProxy-Lite.toml`.
- [Server compatibility](https://docs.papermc.io/velocity/server-compatibility/) — Forge ≥ 1.20.2 works (modern forwarding needs ProxyCompatibleForge or SpongeForge); the page lists **no NeoForge entry**, which is why §NeoForge below went to the source.

### What the source says (read 2026-11-30, not the docs page)

- `PaperMC/Velocity` `proxy/src/main/resources/default-velocity.toml`, extracted **from the exact pinned jar** (`velocity-4.3.1-45.jar`, sha `0844bcab…`): `config-version = "2.9"`, `bind = "0.0.0.0:25565"`, `online-mode = true`, and — the one that matters — **`player-info-forwarding-mode = "NONE"`**. A proxy that only "booted once" forwards nothing and every player looks like they came from the proxy with an offline UUID. The fleet must set `"modern"` explicitly.
- `PlayerInfoForwarding` (Velocity's enum) is `NONE | LEGACY | BUNGEEGUARD | MODERN`; `ConnectionTypesKt.mapConnectionType` picks `LEGACY_FORGE` or `MODERN_FORGE` from the backend's own register payload (`ModernForgeConstants.MODERN_FORGE_TOKEN = "FORGE"`), so a modded backend's *connection* is handled without a mod — but forwarding is a separate question.
- Velocity's `main` (`4.3.2-SNAPSHOT`) is replacing the single `player-info-forwarding-mode` key with a `[forwarding]` section of per-hostname `rules` (`mode = vanilla|modern|legacy`, `apply-to-all`, `hostname`, `inject-count`). **Not in 4.3.1-45.** Note for the next proxy bump: the converge keys move.
- `neoforged/NeoForge` `src/main/java/net/neoforged/neoforge`: grepping for `velocity` finds only physics (`Vec3` velocity), and `forwarding` finds **nothing**. The loader has no proxy support of its own.
- [Proxy Compatible Forge](https://modrinth.com/mod/proxy-compatible-forge) (`adde0109/Proxy-Compatible-Forge`) is the mod PaperMC's own forwarding doc points at, and its Modrinth metadata declares `loaders = [forge, neoforge]`: "brings Velocity's modern, BungeeGuard, and BungeeCord legacy player info forwarding modes to Neo/Forge servers". Supported: **NeoForge 1.20.1 – 26.2**. Config: `config/proxy-compatible-forge.toml`, keys `forwarding.enabled`, `forwarding.mode` (default `"MODERN"`), `forwarding.secret`; plus `online-mode=false` in `server.properties`.
- **The blocker is a version, not a capability:** the newest PCF release (`v1.3.1`, 2026-08-31) declares MC up to **26.2**, and the fleet pins NeoForge `26.3.0.115`. Upstream PR **#94** (opened 2026-11-02, *closed unmerged*) documents why 1.3.1 cannot run on 26.3 — `ModConfig.Type.COMMON` was removed in NeoForge 26.3, so PCF dies during mod construction with `NoSuchFieldError: … ModConfig$Type COMMON` — and the author reports the fix tested on MC 26.3 / NeoForge 26.3.0.99 / Velocity 4.3.1. Nothing open in the repo tracks 26.3 today.
- The other candidates are worse, by download count and by versions: `neoforged-velocity-support` newest build is MC 26.1.2; `NeoVelocity` stops at 1.21.x; `NeoForwarding` at 1.21.4. PCF is the one.
- `FabricProxy-Lite` **2.12.0** carries game versions `26.1.1, 26.1.2, 26.2, 26.3` → the `fabric` node is supported at the pinned MC with no staleness.

## Goals

- `velocity.toml` `[servers]`/`try` derived from `configs/pins.env`, not hand-edited anywhere.
- The proxy binds `24587` on first start, and its healthcheck matches.
- One forwarding secret, generated once on the proxy, delivered to each proxied backend, never in git and never printed.
- Each proxied backend: `online-mode=false` and forwarding configured, so a direct connection to `25565` cannot forge a login. (Restricting the port at the network layer is the operator's firewall/NAT job, deliberately not this repo's.)
- Cutover per node, at the operator's pace, reversible with one pin line and one deploy.
- Everything assertable: a deploy that ends green means the proxy answers and the backends refuse direct logins.

## Non-goals

- Velocity plugins (LuckPerms on the proxy), `forced-hosts` beyond `try`, `ping-passthrough`, query protocol — the fleet design already defers "Velocity (205) plugin handling". With no routing plugin, `try` is what decides where a player lands; a `[servers]` entry an operator has not cut over yet simply stays reachable the way it is today.
- **Network-level protection (firewall / NAT rules).** jcallen handles those. What this plan still guarantees without them: a direct connection to a backend's `25565` cannot complete a login as someone else, because Velocity modern forwarding makes the backend require a login intent signed with `forwarding.secret` — the security doc's "second layer". The firewall is what would additionally keep a would-be impostor off the port; its absence is a hardening gap, not an impersonation hole, as long as the secret stays on the fleet's own hosts.
- Moving or reusing legacy LXC 101.
- Making Velocity's own data survive a `qm destroy` (see below).
- Fixing the four nodes' current drift off `containers/images.json` (that is the gitops plan's job); this plan only refuses to proxy a node that is not running its declared image.

## Approaches considered

**A. Render config in the deploy, write it onto the host data dir.** Straightforward and matches
how the repo `_push`es units. Rejected for two reasons: `/data` is `podman unshare chown
-R 1000:1000`'d, so a host-owned `velocity.toml`/`paper-global.yml` is not writable by the
container's uid 1000 and the server cannot save its own config; and the generated files
(`velocity.toml`, `paper-global.yml`) must come from the running server's version, not from a
template we maintain by hand.

**B. Config as env vars, converged inside the container entrypoint** — **chosen.** The image is
already authoritative for anything under `/data` (`containers/lib/plugin-seed.sh`), the entrypoint
owns the volume's permissions, and the fleet's knowledge (ports, IPs, secret) arrives the way
every other fleet value already arrives: as `Environment=` lines in the quadlet unit the deploy
renders. One shared POSIX-sh lib converges the files the software itself generated.

**C. Ansible/pyinfra templates of `velocity.toml` and `paper-global.yml` committed to the repo.**
Fewest moving parts, but pins us to hand-tracking `config-version` and Paper's whole global
config across every image bump — the drift `containers/images.json` exists to prevent.

## The design

1. **Proxy runs where the fleet already reserved it:** uCore VM 205 at `10.10.10.52`, Velocity
   as a rootless quadlet container following `velocity:stable`, the same `AutoUpdate=registry`
   convergence as the game nodes. New `tasks/proxy.py` rather than a branch in
   `tasks/gameserver.py`, whose whole middle section is world-disk machinery a proxy has no use for.
2. **A new `scripts/fleet/30-create-proxy.sh`, deliberately not in `20-create-nodes.sh`'s
   `NODES`.** That script's pre-flight refuses a run until every listed node's *world* is
   provably on its host-owned zvol. A proxy has no world; putting it in that list means
   teaching the fleet's most dangerous guard about a node it cannot protect. The proxy VM is
   created the same way (same `templates/fleet.ign.butane`, same rebase) by its own short script.
3. **No second disk for 205.** Its `/srv/velocity/data` holds `velocity.toml`,
   `forwarding.secret` and logs. Losing it means: config is re-rendered by the next deploy, and
   the secret is regenerated and re-pushed to the backends by the next backend deploy (a proxy
   rebuild therefore requires re-deploying the proxied nodes). Accepted trade-off: the zvol
   machinery protects worlds, and duplicating it here would buy one extra redeploy.
4. **The image carries its own default config.** `containers/velocity/Dockerfile` extracts
   `default-velocity.toml` *out of the jar it just verified* at build time, so `config-version`
   always matches the shipped proxy. On start, `entrypoint.sh` seeds `/data/velocity.toml` from
   it when absent and then converges the keys the fleet owns from env: `bind`, the whole
   `[servers]` body (`name = "ip:port"` lines), `try`, `player-info-forwarding-mode`,
   `online-mode`. Everything else in the file stays upstream's.
5. **Backends converge their own front-door config** in the same way, from
   `VELOCITY_SECRET` (+ `PROXY_ONLINE_MODE`) in their quadlet units, via a shared
   `containers/lib/proxy-config.sh` sourced by the `papermc` and `fabric` entrypoints:
   `server.properties online-mode=false`; Paper `config/paper-global.yml`
   `proxies.velocity.{enabled,secret,online-mode}` (and `spigot.yml settings.bungeecord=false`);
   Fabric `config/FabricProxy-Lite.toml secret`; NeoForge `config/proxy-compatible-forge.toml`
   `forwarding.secret`. Each mod's jar is **added to `containers/images.json`** so CI bakes and
   sha256-gates it like every other plugin (Fabric's is ready at 2.12.0; NeoForge's is gated on
   the version question in §NeoForge).
   With `VELOCITY_SECRET` unset, the converger does nothing — an unproxied node behaves exactly
   as it does today, which is what makes the cutover per-node.
6. **One pin decides who is proxied:** `PROXY_NODES="…"` in `configs/pins.env`.
   `tasks/gameserver.py` sets `VELOCITY_SECRET` (read from the live proxy over ssh, the same
   "fetch, don't duplicate" pattern `20-create-nodes.sh` uses for the sssd bind password) only
   for those nodes, and **refuses** a listed node whose secret it cannot read: an
   `online-mode=false` server with nothing to authenticate its logins is the exact hole the
   security doc warns about, so this fails closed. Nothing else is required of the node, so
   cutting a node over and rolling it back are one pin line plus one deploy each.
7. **`forwarding.secret` is generated, not shipped:** `openssl rand -hex 16`, mode `0600`,
   created on the proxy if absent, never echoed, never committed. Rotation = delete it, redeploy
   the proxy, redeploy the proxied nodes.
8. **Ports:** clients → `10.10.10.52:24587` (the Omada forward the old plan already assumed);
   proxy → backends `10.10.10.5x:25565` (unchanged, so no volume or firewall churn).
   `try = ["lobby"]`. Note for the operator: legacy LXC 101 must never be given `.52`.

## Left to the plan

Resolved while researching: `fabricproxy-lite` **2.12.0** (`FabricProxy-Lite-2.12.0.jar`, MC
`26.1.1…26.3`) and `proxy-compatible-forge` **1.3.1** (`proxy-compatible-forge-1.3.1.jar`, MC ≤
`26.2`). Both arrive through `scripts/resolve_plugins.py`, which computes the sha256 Modrinth does
not publish, and `scripts/ci_gate.py` then demands a `-pN` bump for each touched image. What is
left to the plan: the wording of the `operations.md` runbook entries.

## Decided since the first draft

- **No cutover in this plan.** jcallen redeploys when ready. The plan therefore builds the
  automation and leaves `PROXY_NODES` empty; its last task is the checklist to run after a node
  is deployed, not a schedule for deploying one.
- **Network protection is the operator's.** No `nft` table, no guard unit, nothing in this repo
  touching `iptables`/`nftables`/NAT.

## NeoForge: it works, and here is the exact way

NeoForge joins the proxy through **Proxy Compatible Forge**: one jar (`proxy-compatible-forge-<ver>.jar`)
in `mods/`, `config/proxy-compatible-forge.toml` → `forwarding.secret` (and `forwarding.mode = "MODERN"`, its
default), `server.properties` → `online-mode=false`. Velocity needs nothing NeoForge-specific: it detects
a modern-Forge/NeoForge backend from the backend's register payload on its own. That is the whole setup,
and it is the same three-file shape the Paper and Fabric nodes already need — so `converge_backend_frontdoor`
grows one more file and the `neoforge` image grows one baked mod, and nothing about the design is
loader-specific.

That leaves one mismatch to settle: PCF's newest build covers **MC 26.2**, and the image pinned
NeoForge **26.3.0.115**, where PCF 1.3.1 crashes at mod construction (`ModConfig$Type.COMMON` removed;
upstream PR #94 fixes it and is unmerged). So either the loader moves down a series or the proxy waits.

### Decided (jcallen, 2026-11-30): pin NeoForge back to MC 26.2

`containers/images.json` → the `neoforge` entry:

| | from | to |
|---|---|---|
| `args.NEOFORGE_VERSION` | `26.3.0.115` | **`26.2.0.95`** — newest `26.2.*` on `maven.neoforged.net` |
| `args.NEOFORGE_SHA256` | `e451494c…6a2a` | **`2805c5c90a31223815979aa9feaaf7fb3a1859d5c09cdd8d6c8a14442ab6f2a8`** — read from `neoforge-26.2.0.95-installer.jar.sha256` beside the artifact, so no download is needed to pin it |
| `version` | `26.3.0.115` | `26.2.0.95-p1` — a plugin set changed without a new `-pN` is refused by `scripts/ci_gate.py` |
| `plugins` | `[]` | + `ProxyCompatibleForge` 1.3.1 (Modrinth `vDyrHl8l`/`qiZ49HIW`, `proxy-compatible-forge-1.3.1.jar`, `mc: ["26.2"]`, no required deps), sha256 computed by `scripts/resolve_plugins.py` |

**What it costs:** one MC series of loader, on a node that has never held a world — verified 2026-11-30:
`/srv/neoforge/data` is empty, VM 204 has no running container and no local `neoforge` image. There is no
26.3 world to open in 26.2, so no "data is from a newer version" refusal to fight. If a world ever does
exist there, a pin change down a series must copy it first — and that is exactly what the PR re-checks.

**The invariant this creates, and what holds it:** the `neoforge` image's loader series and PCF's supported
MC have to move together — a loader bump past PCF's ceiling bricks the node at mod construction. No new
gate is needed: `tests/test_manifest.py::test_plugins_declare_mc_for_their_image` already requires every
plugin's declared `mc` to contain the image's pinned MC series, so bumping the loader while PCF still says
`26.2` fails CI. It also means going back up to 26.3 is one commit (loader + PCF + `mc`), and `stale: true`
is already there to flag a plugin that trails the series on purpose, the way OPanel does.
