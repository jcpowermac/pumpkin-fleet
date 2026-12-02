# Fleet node table + a server-type-agnostic canary — design

Date: 2026-12-01. Live state below was measured on pve3 on this date, not assumed.
Plan: `docs/superpowers/plans/2026-12-01-fleet-node-types.md`.

## Intent

Retable the four game nodes, and stop the canary from proving exactly one server type.

| node | server type |
|---|---|
| lobby | fabric |
| knighted | papermc |
| survival | fabric |
| neoforge | neoforge |

Against today (`tasks/gameserver.py` `WORKLOADS`): lobby flips `papermc`→`fabric`,
`plugins`→`knighted`, `vanilla`→`survival`, neoforge unchanged.

Why the canary changes with it: the canary is a **node** (`CANARY_NODE`), so `stable-next`
only ever exercises whichever image that one node runs. Every other image type reaches
`stable` unproven. The fix is a proof step that is agnostic to server type: for each game
image, start a container, confirm the server really answers, stop it, next type.

## Current state (measured 2026-12-01)

- `qm list`: only **201 lobby** and **205 velocity** exist. 202/203/204 were never created,
  so the two renames cost nothing on the hypervisor.
- `pool/mcdata/lobby` is the only world: 268 MB referenced (6.6 MB in `world/`), **0
  snapshots**. Operator ruled the VM data not worth preserving, so no backup or migration
  task gates this change.
- 201 runs `papermc:stable`, `online-mode=false`, behind the proxy; its `plugins/` holds
  LuckPerms/Via*/`opanel-paper.jar` (93 MB) and `data/` holds 166 MB of paper launcher
  leftovers. Fabric reads `mods/`, never `plugins/`, so all of that is inert, not removed.
- Every game VM is created `--memory 4096 --cores 4` (`SPIKE_MEM_MB`), while `WORKLOADS`
  gives neoforge a **6g** container limit. See *Findings*.

## Goals

- One node table, four names, in the repo's five places that each carry a node list, in
  agreement, with a test that fails CI when they drift.
- A repeatable proof that every game image the fleet runs boots and answers on real x86
  hardware, against a chosen channel tag, and restores the node it ran on.
- lobby converted to fabric on the live node, with the one operator action that makes the
  image change take effect written down.

## Non-goals

- Preserving or migrating any world, plugin or permission state. Data is disposable by
  operator decision (2026-12-01).
- ~~Per-node plugin sets.~~ **Superseded the same day** — see *Amendment (2026-12-01)* below: each
  server gets its own plugin set, built as its own image.
- Wiring the proof into `scripts/promote.sh`. Promotion is registry-side and offline;
  making it ssh into a node and run containers would couple a rollback path to fleet
  uptime. The proof's exit code is the gate, run by hand or by timer, and the runbook says
  to run it before each promotion.
- A single node list read by everything (see Approaches B/C).

## Approaches

### 1. Making the rename complete

Six places name the fleet: `WORKLOADS` (image + memory per node), `inventory/hosts.py`,
the `NODES` arrays in `scripts/fleet/20-create-nodes.sh` and `15-ensure-data-disks.sh`,
`NODES` in `scripts/fleet/proxy.py`, and `configs/pins.env` (`VMID_*`, `IP_*`,
`CANARY_NODE`). Nothing today checks they agree.

- **A. Rename all six, add one guard test.** Substitution plus a test asserting the node
  sets those five sources claim are identical. Small diff, no behaviour change beyond the
  rename; the duplication stays, the drift stops.
- **B. One `FLEET_NODES` line in `pins.env`, read by `proxy.py` and both scripts.** Deletes
  three duplicated lists, and rewrites `20-create-nodes.sh` — the script that destroys VMs,
  whose ordering rules are documented at length — for a naming change.
- **C. One node table** (name, vmid, ip, image, memory) with everything derived from it.
  The right eventual shape, unrelated to this design; it puts an unproven refactor under
  the fleet's most delicate scripts.

**Picked: A.** The guard test is what actually protects a rename; B and C are refactors
that would need proving in their own right.

### 2. Where the proof container comes from

`Network=host` means only one server can hold 25565 at a time, so "start, confirm, stop,
next type" is forced by the network model, not chosen.

- **A. Throwaway container per type**, its own volume, production limits, production port,
  node's own container stopped for the duration and restored afterwards. Proves the thing
  that varies per type — right architecture, boot, mods/plugins load, world generates,
  status ping answers — with the quadlet unit and the world on disk left untouched.
- **B. Rotate the node's real quadlet unit** through the four images. Proves the whole path
  including the zvol mount guard and AutoUpdate, but each type writes into the node's data
  dir (fabric's `mods/` and neoforge's would sit side by side, and neither image's seed list
  removes the other's jars), and the node leaves its role for the whole run.

**Picked: A.** Proving B's path is a per-node concern (prove it once per node), not a
per-image one. Re-add B later if a quadlet-level failure ever survives A.

## Design

### The node table

`knighted` and `survival` take the slots their predecessors held — 202/`10.10.10.55` and
203/`10.10.10.56` — since those VMs do not exist. Pins become `VMID_KNIGHTED`,
`IP_KNIGHTED`, `VMID_SURVIVAL`, `IP_SURVIVAL`. `CANARY_NODE=knighted` (same slot as the
old `CANARY_NODE=plugins`). `PROXY_NODES=lobby` and `PROXY_TRY=lobby` are unchanged, and
`proxy.py`'s `NODES` becomes `("lobby", "knighted", "survival", "neoforge")`.

Container limits follow the image type as today: fabric 3g/2G, papermc 4g/2G,
neoforge 6g/4G.

### The guard test

`tests/test_node_lists_agree.py`: the node set in `WORKLOADS`, `inventory/hosts.py`,
`proxy.py`'s `NODES`, and the two scripts' `NODES` arrays are equal; every node has a
`VMID_*` and an `IP_*` in `pins.env`; `CANARY_NODE` and `PROXY_TRY` each name a node.
`WORKLOADS` is read with `ast` (importing `tasks/gameserver.py` needs pyinfra host
context). This is also what catches a half-applied rename in review.

### The proof rig

`scripts/fleet/prove-images.py`, run from the laptop, `run=subprocess.run` injectable for
its tests in the house style of `proxy.fetch_secret`. Resolves the host from
`CANARY_NODE` → `IP_<NAME>` in `pins.env`, and the type list from
`containers/images.json` minus `velocity` — no new list, so a fifth image type is proved
automatically.

Per type, in `images.json` order, against `--channel` (default `FLEET_CHANNEL_CANARY`):

1. `podman run -d` named `prove-<image>`, image `<registry>/<image>:<channel>`, `--network
   host -p`-free (host networking), `-v prove-<image>:/data:Z`, `EULA=true`,
   `JAVA_MEMORY=<from WORKLOADS for that type>`, `--memory <same limit>`,
   `--stop-timeout 60`. The named volume is reused between runs on purpose: a re-run then
   proves boot **on an existing world**, which is what an image promotion actually does to
   a node. To reset: `podman volume rm prove-<image>` on the node.
2. Poll `python3 /usr/local/lib/fleet/mc-ping.py 127.0.0.1 25565` (already installed on
   every node, and the same proof `reboot-gate.py` trusts) until it answers, up to 300 s;
   require readable JSON with a `players` object. If the container leaves `running` first,
   fail and print the last 40 lines of `podman logs`.
3. `podman stop -t 60`, then require the container to be `exited` — a clean stop is part of
   the proof, because a server that cannot shut down on SIGTERM loses world state.

Before any of it: ping 25565; if the node's own server answers **with players online**,
refuse and exit non-zero. Otherwise `systemctl --user stop <canary>.service`, and restore
it (`systemctl --user start`) on exit through a trap, including on failure — the rig must
not leave the canary down. Nothing else on the node is touched: no unit rewrite, no pull
outside the run, no change to the world or the quadlet.

Exit non-zero if any type failed, with the per-type results printed as one line each
(image, channel, boot seconds, ping MOTD and player count, stop state) and the failing
type's log tail above the summary.

### Cutover (operator, after the code lands)

1. `pyinfra inventory/hosts.py --limit lobby tasks/gameserver.py` — writes the lobby unit on
   `fabric:stable`. **`systemctl --user restart lobby.service` on the node is required**:
   the deploy's `systemctl --user start` is a deliberate no-op on a running unit, so without
   the restart lobby keeps serving papermc.
2. Join and check: fabric loads, `mods/` populated, `plugins/` ignored, no crash-reports.
3. `20-create-nodes.sh` / `15-ensure-data-disks.sh` then create knighted, survival and
   neoforge on their slots; each is a normal first deploy, in the order their headers give.
4. `python3 scripts/fleet/prove-images.py` proves all four `stable` images on the canary
   before the next promotion cycle starts.

### Docs

`docs/operations.md`: the fleet table, the day-2 line for the rig (and that it stops the
canary's container), and the lobby restart step. `AGENTS.md`: the node/type table where it
currently says `lobby -> papermc`. `README.md` node list.

## Findings to decide separately

- **neoforge cannot run as specified on the current node shape.** `WORKLOADS` asks for a
  6g container inside a 4096 MB VM; the cgroup limit is above the host's RAM, so the kernel
  OOM-kills java before the limit is reached. No neoforge node exists yet, which is why this
  has never bitten. Either the node is created bigger (needs a per-node memory pin, since
  the shape today is one `SPIKE_MEM_MB` for all four) or neoforge's limit drops. **The rig
  does not hide this**: it runs the type's own limit, so proving neoforge on a 4 GB canary
  fails honestly rather than green.
- The lobby world inherits paper's `server.properties` keys; fabric ignores them. Harmless,
  but a fresh `server.properties` is what a rebuilt node gets, so lobby's settings and a
  rebuilt node's will differ until someone resets the file.

## Amendment (2026-12-01): every server gets its own plugins

The operator's second requirement — each Minecraft server has its own plugins — amends
"No per-node plugin divergence in v1" in
`docs/superpowers/specs/2026-11-26-fleet-plugin-gitops-design.md`:31, and voids this design's
non-goal about it. The server-type level above is what makes it cheap: a node names a type, the
type is a base image, and the node's own image carries its own plugin set.

**Built as one image per server.** `containers/images.json` gains an entry per node — `lobby`,
`knighted`, `survival`, `neoforge` (plus `velocity`, which is not a game server) — each declaring
`"type": "<base>"`, which names `containers/<base>/Dockerfile` and the base server's build args.
The Dockerfiles and their `PLUGIN_TRIPLETS` plugin stages do not change at all: a per-server image
is the type's Dockerfile built with that server's plugin triples and tagged `pumpkin-fleet/<node>`.

Why this and not a deploy-time overlay pushing jars into the data dir: baking keeps the one
invariant the whole control plane rests on — plugins are CI-resolved, sha256-verified, carried
inside the image, and delivered to a running node by `podman-auto-update.timer` with no ssh.
A pushed overlay would deliver plugins through the deploy instead, drop checksum verification to
run time, and leave `AutoUpdate` shipping half the change. Cost: the build matrix is four game
images instead of three (lobby and survival share the fabric base layer, so the extra cost is the
plugin stage and the push), and a promote names a server, not a type.

**Manifest duplication is deliberate, and the pipeline makes it safe.** Two fabric servers each
declare their full plugin set, so `lobby`'s entry reads as exactly what `lobby` runs and the build
needs no inheritance lookup. The shared pins are machine-maintained — the bump bot resolves every
entry against the same upstream — and `tests/test_node_lists_agree.py` refuses two servers of one
type disagreeing about a plugin they both declare, or about the base server version. Full plugin
inheritance (a base entry that node entries extend) was rejected: it needs merge logic in the
resolver, the gate and the workflow's jq to save ~40 lines of JSON the bot writes anyway.

Consequences that follow from the manifest shape, all of them wanted:
- `expected-plugins.<name>.txt` and `verify-plugins.py --image` become node-scoped, so two fabric
  servers with different jars are each checked against their own set.
- `scripts/resolve_plugins.py` resolves per server: a bump PR updates `lobby` and `survival`
  separately, and `--only` names a server.
- `scripts/fleet/prove-images.py` proves server images, so `survival`'s image is proved even
  though the canary is `knighted`. The proxy drops out because its `type` is not a game type, not
  because a name is hardcoded.
- A channel moves per server: `stable-next` for `survival` is only as proven as §5.13 makes it.

## Calls made in this design (not operator decisions)

- Reuse 202/.55 and 203/.56 for knighted and survival; keep `PROXY_NODES=lobby`,
  `PROXY_TRY=lobby`.
- `CANARY_NODE=knighted`: the canary is a slot and a proof host, not a server type.
- The rig stops the canary's own container for its run rather than using an offset port, so
  the proof runs on the production port under the production memory limit; a second server
  on a 4096 MB VM would fail for memory and read as an image failure.
- Proof volumes persist between runs; no `--fresh` flag, the reset is documented.
- One timeout (300 s) for all types, not per-type tuning, until a type proves it needs one.
- The rig's image list comes from the manifest entries whose `type` is a game type in `nodes.py`
  (`velocity` is not one), so no image name is hardcoded in the rig.
- A server's image is named for the server (`pumpkin-fleet/lobby`), and its `type` names the
  Dockerfile and the base server version. The registry path is never hand-written twice:
  `nodes.py` holds the registry, the manifest holds the names.

## Amendment (2026-12-02): the canary node is deleted; release proof is a VM that dies

The operator's words when shown the running fleet: *"I don't want a minecraft server that is
production to run a canary, that doesn't make sense to me. when a new container is to be released it
should be tested on a temporary machine, cycled between the server types, then deleted."*

That kills `CANARY_NODE`. The canary was the wrong shape in both directions at once: it put unproven
bytes in front of players on a node that also had a world on it, and — because a canary is one node
running one server — it proved exactly one of the four servers before `stable` moved. Every other
server reached the fleet having been run by nothing. The design below replaces the *slot* with a
*machine that exists for the run*.

### What replaces it

`scripts/fleet/45-prove-release.sh`: create → prove → destroy.

| | |
|---|---|
| VM | `VMID_PROVE` (191), `IP_PROVE` (`10.10.10.98`), `MEM_MB_PROVE` (8192 — the largest game type's container, because the rig boots every type in it in turn) |
| Shape | the same qcow2 and the same `templates/fleet.ign.butane` as a node, so the thing under test runs in a node-shaped machine — and **no `scsi1`, no zvol, no `/var/srv`**: it holds nothing, which is what makes an unconditional destroy safe |
| Cycle | `prove-images.py` boots every game server in `containers/images.json` (its `type` ∈ `nodes.SERVER_TYPES`), status-pings each, stops each — one at a time, because they all bind `25565` on `Network=host` |
| Destroy | an `EXIT` trap: a proof that fails halfway still deletes the VM, because a proof VM left running is a VM someone mistakes for a node |
| Ownership | created with `description: fleet-prove`; refuses a `VMID_PROVE` that names a fleet VM, and refuses an existing VM at that ID whose description is not the marker. `tests/test_node_lists_agree.py` checks the pins for the same collision from the other side |
| Room | refuses to create it unless pve3 has `MEM_MB_PROVE` + 1 GB free — an 8 GB VM on a tight host OOM-kills the fleet, not the proof |
| Flags | `--channel TAG` (default `PROVE_CHANNEL`), `--recreate`, `--keep`, `--dry-run` |

### Channels after the change

- Every node renders `FLEET_CHANNEL` (`stable`). `channel_for(node)` became `fleet_channel()`: there is
  no per-node channel left to choose, and a function whose only branch was a canary comparison is a
  way to accidentally put a production node on an unreleased build.
- `stable-next` stays, with a different consumer: CI still publishes it on every merge, and the proof VM
  is the only thing that pulls it. A build reaches a player only through a promote dispatch.
- The OS follows the same rule: `pumpkin-os:latest` is BlueBuild's daily build and **nothing follows
  it**. `OS_TAG_CANARY` is gone, and `knighted` — which had been created on `:latest` — was hand-rebased
  to `:stable` (spike-notes §14 has the recipe) and rebooted onto it.

### What this cost, and what it does not buy

The old promote runbook ("join the canary, check the server, promote its digest") is gone, and with it
the only *human* look a build got before promotion. A proof run says an image boots, loads its
mods/plugins far enough to answer a status query, generates a world and stops on `SIGTERM`; it does not
say the server is fun, or that a plugin behaves. `--keep` exists so an operator can join the proof VM
(`10.10.10.98:25565`) and play the build before promoting — that is the replacement for joining the
canary, and it is optional now rather than the gate.

A proof VM proves the *image*. The quadlet unit, the zvol mount and `podman-auto-update.timer` are
per-node and are still proven by deploying the node; a fresh VM cannot show a node's boot path.

The cost, measured on the first real run: **4 minutes end to end** — a 10 GiB qcow2 import, a 148-second
first boot (the Ignition rebase onto `pumpkin-os:stable` plus its reboot), four servers booted and
stopped one after another, and the delete. The rebase is the only variable part, so a VM worth keeping
is worth keeping: `--keep` leaves the machine up, the next run reuses it (still re-checking the booted
deployment), and the destroy stays unconditional for every run that was not told otherwise.

### Live effects of this decision

`knighted` moved from `knighted:stable-next` to `knighted:stable` (redeploy, restart, verify, ping) and
from `pumpkin-os:latest` to `pumpkin-os:stable` (rebase, reboot, container returned on its own —
`WantedBy=default.target` plus linger, not `enable`). No node in the fleet now follows a channel that
CI moves without a human.
