# pumpkin-fleet

Pyinfra repo standing up the Minecraft fleet on **pve3** (172.31.12.99): 4 uCore
(FCOS/OSTree) game VMs (201-204) behind a Velocity proxy VM (205), authentik LXC (150), plus
existing Velocity/Traefik
LXCs. Access: `ssh root@172.31.12.99` (key-based); `pct exec <vmid>` for LXCs,
`qm` for VMs.

## Read first

- `docs/operations.md` — **the operator guide**: fleet table, infrastructure and state diagrams
- `docs/edge-handoff.md` — **live state and open work** (fleet-state section dated 2026-12-02 supersedes the 2026-11-30 numbers): the edge (LXC 106) as built, the
  MFA-gate override, what is and isn't reachable from the internet, and the ordered list for letting
  players in (including that the worlds have no backups). Start here before touching the edge.
  (Mermaid), day-2 runbooks, command reference, what the tooling refuses to do. Start here for
  anything that is a *how do I* question.
- `docs/superpowers/specs/2026-11-26-fleet-plugin-gitops-design.md` — the current fleet design
  (container images, `stable`/`stable-next` channels, the data zvol, the bump bot), with its plan
  in `docs/superpowers/plans/2026-11-26-fleet-plugin-gitops.md`. Newer than `docs/plan.md` where
  they disagree.
- `docs/plan.md` — the deployment plan (checkbox-tracked, one task at a time).
- `docs/ldap-sssd-offline-investigation.md` — **open investigation**: a rebuilt node intermittently
  refuses LDAP logins because sssd marks the domain offline on a dead pooled LDAPS socket. Measured
  facts, what was ruled out, and the upstream (sssd/authentik) issue map.
- `docs/spike-notes.md` — **everything learned the hard way**, organized as
  symptom-recognisable sections. Check it before fighting any infra problem.
- `docs/ldap-handoff.md` — authentik LDAP setup; current state in §10 (LDAP bind fix) and §11–12 (sssd on the game nodes + cockpit login, incl. all the sssd/cockpit gotchas).
- `docs/capacity-test-research.md` — **parked work**: how to load-test a node with ~34 simulated players.
  Research is done, nothing is chosen or built; §7 is the open question to answer first, §9 the first spike.

## Scope note (2026-11-24)

**Ignore the legacy minecraft LXC fleet on pve3 (VMIDs 100-107: sr, velocity, usc,
CMCS, pangolin, cmcs2, traefik, lobby) — they are the old LXD/LXC stack being
replaced by this repo's uCore VMs (201-204) + LXC 150.** **Do not touch them** (2026-11-26): no migration, no copies
out of them, no stopping them — plan Task 8 is descoped. LXC 150 (authentik) is part of *this* fleet and stays in scope. **Exception (2026-11-30): VMID 106** — the legacy traefik LXC there was destroyed and the ID reused for
*this* fleet's edge (unprivileged traefik LXC, `10.10.10.10`, `scripts/fleet/35-create-edge.sh` →
`40-deploy-edge.sh`, runbook in operations.md §6.1). It holds only `/etc/traefik`, including `acme.json`.

**Minecraft data lives on a second disk** (2026-11-26): each game VM has `scsi0` = disposable OS disk and `scsi1` =
host-owned ZFS volume `pool/mcdata/<node>`, attached as `/dev/zvol/...` so `qm destroy --purge` cannot delete it. Verified
on pve3 with a throwaway VMID. See the fleet design doc §2b.

## Scope note (2026-11-26): pumpkin is out

**Pumpkin (the Rust server + PatchBukkit + the native OPanel cdylib) is no longer used in
the fleet and is no longer in the tree.** `containers/images.json` holds one entry per
**server** (`lobby`, `knighted`, `survival`, `neoforge`, `velocity`), each declaring the **base** it
is built from (`type`), and `scripts/fleet/nodes.py` maps each node to its **server type**:
`lobby -> fabric`, `knighted -> papermc`, `survival -> fabric`, `neoforge -> neoforge`. A node never
names an image: the image is the node's own name (`pumpkin-fleet/lobby`), and its `type` names
`containers/<base>/Dockerfile` plus the container limits. glibc is still required, but by `neoforge`
(see `containers/README.md`).

## Scope note (2026-12-01): node names, and per-node plugins

Nodes are `lobby` (201), `knighted` (202), `survival` (203), `neoforge` (204); `plugins` and
`vanilla` are retired names — `tests/test_node_lists_agree.py` fails if any list in the repo still
uses them. Design: `docs/superpowers/specs/2026-12-01-fleet-node-types-design.md`.

**Every server has its own plugins**, which amends "No per-node plugin divergence in v1" in
`docs/superpowers/specs/2026-11-26-fleet-plugin-gitops-design.md`:31. Built as **one image per
server** (the spec's *Amendment (2026-12-01)* explains why not a deploy-time overlay): a plugin added
to `survival` never reaches `lobby`, channels move per server (`-f image=<server>`),
`expected-plugins.<node>.txt` is per node, and `--only <server>` bumps one server. The two fabric
servers duplicate their shared pins on purpose — `tests/test_node_lists_agree.py` refuses any drift.

## Versions are a security surface: newest *released*, and checked, not recalled

- **Never pin an old base image.** `fedora:42` sat in all four `containers/*/Dockerfile` while
  Fedora 45 was current — 42 is long past EOL, so every CVE upstream fixed in the last year never
  reached the images we ship. Fedora releases every ~6 months and supports only the newest two, so
  anything older than newest-1 is unpatched by definition. Java rides the current LTS (25; the GA
  feature releases 26/27 are ~6-month branches), Python tracks the current release (3.15).
- `uv run python scripts/check-base-images.py` prints pinned vs newest-released for every `FROM`,
  and exits 1 when something can move. Run it when touching a Dockerfile, when a CVE lands, and
  when picking this repo up after a gap. It is **not** in CI on purpose: a red `tests` job silently
  un-publishes the images of the push that follows it (spike-notes §29), and a network check must
  never get that power. Bump the `FROM` and `tests/test_container_bases.py::PINNED` in one commit,
  then prove with `scripts/fleet/45-prove-release.sh`.
- **A registry tag is not proof that a version shipped.** Docker Hub serves branched Fedora
  composes, so `fedora:46` answered on the registry while 46 was still unreleased. The answer came
  from Fedora itself: `docs.fedoraproject.org/en-US/releases/f45` answers 200 and `f46` answers 404,
  and `pub/fedora/linux/releases/45/` holds a full GA tree. Ask the project (Bodhi, python.org,
  Adoptium, upstream release notes and their manifests) before stating what is current.
- **When uncertain, search or measure — never assert from memory or from a filename.** Every
  expensive mistake in this repo came from confident recall instead of a lookup: a plugin
  version range read off a jar name (gotcha below, twice), a registry tag list read as a release
  calendar (this section), and a version-support table that had rotted (capacity-test-research §3).

## Gotchas that have already cost time

- **A server-type change needs a restart, and the deploy refuses without one.** `systemctl --user
  start` is a no-op on a running unit (that is what stops every redeploy bouncing a live server) —
  which also means a quadlet `Environment=` change reaches no running container until something
  restarts it; `render_quadlet.start_command` now detects that drift and restarts (spike-notes §32).
  So a node switched from papermc to fabric keeps serving papermc — and the deploy now catches that and
  refuses, naming `systemctl --user restart <node>.service`. Run it, then re-run the deploy
  (operations.md §5.3). Prove server images on real hardware with `scripts/fleet/45-prove-release.sh`:
  it builds a throwaway VM, boots every game server in it, and destroys it (§5.5).
- **The nodes are x86_64; the laptop is arm64.** A container proof run locally proves the
  manifest wiring and nothing about the fleet's architecture. `scripts/fleet/45-prove-release.sh`
  is the way to prove a build: it makes a scratch pve3 VM, boots every game image in it, and
  deletes it (§5.5). Ad-hoc `podman run` of a throwaway container on a node still works and risks
  nothing to the live one, but it is the manual version of that script. `podman build --platform
  linux/amd64` + emulated run is the last resort: minutes-slow per boot.
- **Grep as `core` fails silently** (`Permission denied` → empty output reads as
  "line absent"). Use `sudo grep` on `/etc/ssh/**`, `/etc/sssd/**`, systemd units.
- **`PROXY_NODES` in `configs/pins.env` is the pin that decides who is behind the proxy.** A
  listed node runs `online-mode=false` and **refuses to deploy** when the proxy's forwarding
  secret cannot be read — on purpose: an offline-mode backend with nothing signing its logins
  admits any name a client claims. Rolling a node out of the list does *not* restore
  `online-mode=true`; that edit is by hand (operations.md §5.11).
- **Velocity's shipped default is `player-info-forwarding-mode = "NONE"`**, so "the proxy is up"
  says nothing about whether it forwards identity. Grep the file: `sed -n "/^\[servers\]/,/^\[/p"
  /srv/velocity/data/velocity.toml` and `grep -E '^(bind|online-mode|player-info-forwarding-mode)'`
  on 205; a status ping answering proves only that a port is bound (spike-notes §21).
- **authentik LDAP bind flow = the provider's `authorization_flow`**, not
  `authentication_flow` (see spike-notes §15).
- authentik API calls need `Accept: application/json` or you get DRF's HTML page;
  flow endpoints live under `/api/v3/flows/instances/`.
- **A red `tests` job silently un-publishes the images of the push after it**: the matrix covers only
  entries that changed against the previous commit, so a green push following a red one builds nothing.
  Fix, then force: `gh workflow run containers.yml -f image=<server>` (spike-notes §29).
- **A Fabric server does not politely refuse a Paper world** — it crash-loops before binding the port
  (`Overworld settings missing`), which looks like a slow boot. Move `world*` aside first, and it needs
  `sudo`: that data belongs to a subuid, not to `core` (spike-notes §27, operations.md §5.3).
- Nested `ssh … 'pct exec …'` quoting mangles — use
  `pct exec <id> -- bash -s <<'CT' … CT` and `pct push` for files.
- `rpm-ostree rebase` no-ops on an unchanged ref; rebase by `@sha256:<digest>` to pick
  up a rebuild of the same tag.
- **A jar's filename version is a FLOOR — the load range is inside the jar.** OPanel names its
  assets by the *minimum* game version ("the minecraft version on the jar file indicates the minimum
  required game version", upstream's own release note), so `opanel-fabric-26.1-build-2.2.12.jar` on a
  26.3 server is correct, not stale. Ceilings exist only in the manifest, and `neoforge` is where
  that bites: `opanel-neoforge-1.21.5-build-2.2.12.jar` declares
  `[[dependencies.opanel]] modId="minecraft" versionRange="[1.21.5,1.21.9)"` in
  `META-INF/neoforge.mods.toml`, so **NeoForge 26.2 refuses it**. Every neoforge asset upstream has
  ever published (66 releases, 123 neoforge jars) is capped to one MC minor — that, and not a missing
  artifact, is why `neoforge` has no panel; `opanel-forge-26.3` is MinecraftForge, not NeoForge.
  Read the range before adding *or* excluding anything:
  `unzip -p <jar> META-INF/neoforge.mods.toml` (NeoForge) / `fabric.mod.json` (Fabric, where
  `"minecraft": ">=26.1"` is open-ended — that is why the fabric jar works here).
  `scripts/resolve_plugins.py::_mc_floor` compares the filename floor only, so it cannot see a
  ceiling. Mis-read twice from the filename alone: 2026-11-30 and 2026-12-02.
