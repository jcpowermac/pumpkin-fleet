# Fleet node table + server-type-agnostic canary Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Retable the four game nodes (lobby→fabric, knighted, survival, neoforge) behind a first-class server-type model, and add a proof rig that boots and confirms every game image on the canary node.

**Architecture:** One Python module owns the node→type→(image, limits) table and is imported by the deploy task, the proxy topology and the rig; the shell scripts keep their own arrays because they cannot import Python, and a new test fails CI when any of those lists disagree. The rig is a laptop-side Python script that drives `podman` over ssh on the canary node in the house style of `scripts/fleet/proxy.py`.

**Tech Stack:** Python 3.10+ (stdlib only), pyinfra v3 (tasks), bash (pve3/node scripts), pytest, shellcheck.

**Spec:** `docs/superpowers/specs/2026-12-01-fleet-node-types-design.md`

## Global Constraints

- Node slots do not move: knighted = VMID 202 / `10.10.10.55`, survival = VMID 203 / `10.10.10.56`, lobby = 201 / `.54`, neoforge = 204 / `.57`.
- `PROXY_NODES=lobby`, `PROXY_TRY=lobby`, `CANARY_NODE=knighted` after this change.
- Container limits follow the server type: fabric `3g`/`2G`, papermc `4g`/`2G`, neoforge `6g`/`4G` (podman `--memory` / `JAVA_MEMORY`).
- `scripts/` and `scripts/fleet/` are not packages; anything importing them does it through the existing `sys.path.insert` lines.
- No world, plugin or permission state is preserved: operator ruled VM data disposable (spec, "Non-goals").
- Every test stays offline: no pve3, no ssh, no network. `python3 -m pytest -q` must stay green (baseline 273 passed, 7 skipped), plus `bash tests/test_plugin_seed.sh`, `tests/test_promote.sh`, `tests/test_create_nodes_render.sh`.

## Review Focus

- A node named in one place and not another (a half-applied rename): expect the guard test to fail, naming the two sources and the extra names.
- `CANARY_NODE` or `PROXY_TRY` naming a node the fleet does not have: expect a refusal that prints the valid names, never a silent no-op (the canary branch and the proxy's `try` both fail open today if the name is stale).
- The proof rig invoked while players are on the canary: expect it to refuse and exit non-zero without stopping anything.
- The proof rig failing halfway (bad image, timeout, crash): expect the canary's own container running again, and the failed type's log tail printed.
- A deploy that changes a node's server type while its container runs: expect a loud refusal naming `systemctl --user restart <node>.service`, not a green run over a server of the old type (`systemctl --user start` is a deliberate no-op).

---

### Task 1: The server-type table

**Files:**
- Create: `scripts/fleet/nodes.py`
- Modify: `tasks/gameserver.py:41-46` (`WORKLOADS`) and every use of `image_name`, `mem`, `java_mem`
- Modify: `scripts/fleet/proxy.py:22` (`NODES`)
- Test: `tests/test_nodes_table.py`

**Interfaces:**
- Consumes: nothing new.
- Produces: `SERVER_TYPES: dict[str, ServerType]` where `ServerType` is a `NamedTuple(image: str, memory: str, java_memory: str)`; `NODE_TYPES: dict[str, str]` (insertion-ordered, lobby first); `node_names() -> tuple[str, ...]`; `type_for(node: str) -> str`; `limits_for(node: str) -> ServerType`. Unknown node raises `KeyError` naming the valid names.

- [x] **Step 1: Write the failing test** `tests/test_nodes_table.py`: the four nodes map to the four types in the spec table; `type_for("lobby") == "fabric"`; `limits_for("neoforge")` is `("neoforge", "6g", "4G")`; `node_names()` is `("lobby", "knighted", "survival", "neoforge")`; `type_for("plugins")` raises with `"knighted"` in the message.
- [x] **Step 2: Run it, confirm `ModuleNotFoundError: nodes`.**
- [x] **Step 3: Implement `scripts/fleet/nodes.py`** — two module-level dicts (the exact table and limits are in Global Constraints), the three helpers, and the docstring explaining why the type is a level: a node names a type, the type names the image and its limits, so a second node of the same type needs nothing new.
- [x] **Step 4: `tasks/gameserver.py`** — replace `WORKLOADS` with `node_type = nodes.type_for(node)` / `st = nodes.limits_for(node)`, keeping the local names `image_name`, `mem`, `java_mem` so the rest of the file is untouched.
- [x] **Step 5: `scripts/fleet/proxy.py`** — `NODES = node_names()`; delete the literal tuple. `proxy_servers()` still resolves `IP_<NAME>` from pins.
- [x] **Step 6: Run `uv run pytest -q tests/test_nodes_table.py tests/test_proxy_helpers.py tests/test_gameserver_deploy.py -q`; expect PASS** (if a proxy helper test hardcodes the old tuple, that is Task 2's rename surfacing, not this one's — leave it and note it).
- [x] **Step 7: Commit** `feat(gameserver): a node names a server type, the type names the image`

### Task 2: The rename, and the test that keeps the lists honest

**Files:**
- Modify: `configs/pins.env` (`IP_PLUGINS`, `IP_VANILLA`, `VMID_PLUGINS`, `VMID_VANILLA`, `CANARY_NODE`, the `PROXY_*` comments)
- Modify: `inventory/hosts.py`, `scripts/fleet/15-ensure-data-disks.sh:53-56,74`, `scripts/fleet/20-create-nodes.sh:100-115,134`, `scripts/fleet/25-migrate-data.sh:29-30`
- Test: `tests/test_node_lists_agree.py` (create), `tests/test_pve_scripts.py`, `tests/test_gameserver_deploy.py`, `tests/test_proxy_helpers.py`, `tests/test_render_quadlet.py`, `tests/test_proxy_config.sh`, `tests/test_create_nodes_render.sh`

**Interfaces:**
- Consumes: `nodes.node_names()`, `nodes.type_for()`.
- Produces: nothing new; pins names `VMID_KNIGHTED`, `IP_KNIGHTED`, `VMID_SURVIVAL`, `IP_SURVIVAL` (read by `20-create-nodes.sh`, `15-ensure-data-disks.sh` and `proxy.proxy_servers()` through `IP_<NAME>`).

- [x] **Step 1: Write the failing guard test** `tests/test_node_lists_agree.py`, one assertion per source, each naming the source in its failure message. Read the sources without executing them: `inventory/hosts.py` and `tasks/gameserver.py` by `ast` (the latter for the `nodes.NODE_TYPES` literal it now imports is not needed — read `scripts/fleet/nodes.py` directly), the three shell scripts by regex over their `NODES=( … )` blocks and `25-migrate-data.sh`'s `case` pattern, `pins.env` by `render_quadlet.pin()`. Assert: all six node sets equal `nodes.node_names()`; every node has `VMID_*` and `IP_*`; `CANARY_NODE` and `PROXY_TRY` each name a node; `proxy.NODES == nodes.node_names()`.
- [x] **Step 2: Run it; expect FAIL naming `plugins`/`vanilla` in each source.** This is the test that proves the rename is complete, so write it before renaming.
- [x] **Step 3: Rename.** `plugins`→`knighted`, `vanilla`→`survival` in pins (`VMID_*`, `IP_*`, `CANARY_NODE=knighted`), `inventory/hosts.py`, the two `NODES` arrays, `25-migrate-data.sh`'s `case`, and the three "this fleet: …" usage strings. Keep every VMID and IP value where it was.
- [x] **Step 4: Re-run the guard test; expect PASS.**
- [x] **Step 5: Fix the existing suites** that name the old nodes (`tests/test_pve_scripts.py:27,209,655,871-957`, `tests/test_gameserver_deploy.py:29,393`, `tests/test_proxy_helpers.py:28,53-55`, `tests/test_render_quadlet.py:305`, `tests/test_proxy_config.sh:35`, `tests/test_create_nodes_render.sh:58`) by substituting the names, changing no assertion logic. Keep at least one test that a `--only=<old name>` run still refuses, so a retired name cannot be rebuilt by typo.
- [x] **Step 6: `uv run pytest -q` plus the three shell suites; expect the baseline green.**
- [x] **Step 7: Commit** `refactor(fleet): retable the nodes — lobby fabric, knighted, survival`

### Task 3: The proof rig

**Files:**
- Create: `scripts/fleet/prove-images.py`
- Test: `tests/test_prove_images.py`
- Modify: `tasks/gameserver.py` (the running-image check, below)

**Interfaces:**
- Consumes: `nodes.limits_for`, `nodes.node_names`, `render_quadlet.pin`, `containers/images.json`.
- Produces: `python3 scripts/fleet/prove-images.py [--channel TAG] [--node NAME] [--dry-run]`, exit 0 only when every game image booted, answered a status ping and stopped cleanly. Functions: `game_images(images_json: list[dict]) -> list[str]`; `prove(image: str, channel: str, limits: ServerType, host: str, run=subprocess.run) -> Result`; `main(argv, run=subprocess.run) -> int`.

- [x] **Step 1: Write the failing tests** in `tests/test_prove_images.py`, driving `main` with a fake `run` that records argv: (a) every `images.json` entry except `velocity` is proved, in file order, each with `JAVA_MEMORY` and `--memory` from the type table and `-v prove-<image>:/data:Z`; (b) a server answering with `"players": {"online": 2}` aborts before any `podman run`, exit non-zero, nothing stopped; (c) when `podman run` succeeds but the container leaves `running`, the rig fails, prints the last 40 log lines, and the `systemctl --user start <node>.service` restore still appears in the recorded calls; (d) `--dry-run` prints the commands and runs none of them; (e) a clean cycle calls `podman stop -t 60` then requires `exited`.
- [x] **Step 2: Run; expect FAIL `ModuleNotFoundError: prove_images`.**
- [x] **Step 3: Implement `scripts/fleet/prove-images.py`** per the spec's "The proof rig": resolve `<ip>` from `CANARY_NODE` (or `--node`) via `IP_<NAME>`, install nothing, and run everything through one `run(ssh_args(cmd))` helper so the tests see the commands. Sequence: ping players → `systemctl --user stop` → per image `podman run -d --name prove-<image> --network host --memory <limit> -e EULA=true -e JAVA_MEMORY=<heap> -v prove-<image>:/data:Z --stop-timeout 60 <registry>/<image>:<channel>` → poll `/usr/local/lib/fleet/mc-ping.py 127.0.0.1 25565` every 5 s to 300 s, requiring `players` in the JSON → `podman stop -t 60` → require `exited` → next. Restore the node's unit in a `finally`, print one line per image plus the failing log tail, exit non-zero on any failure. Default channel `pin("FLEET_CHANNEL_CANARY")`.
- [x] **Step 4: Add the deploy-side check** to `tasks/gameserver.py`, after `Start {node}.service`: compare the running container's image ref with the unit's, and refuse when the **repository** differs (`podman ps --format '{{.Image}}' --filter name=^<node>$`), with the message naming `systemctl --user restart {node}.service`; when only the tag differs, print that auto-update will follow. Test in `tests/test_gameserver_deploy.py`: switching a running lobby from `papermc:stable` to `fabric:stable` emits a command that fails naming the restart, and a tag-only change does not.
- [x] **Step 5: `uv run pytest -q`; expect PASS.**
- [x] **Step 6: Commit** `feat(fleet): prove every game image on the canary, and say when a node's running image is not the one the unit names`

### Task 4: Docs and the cutover recipe

**Files:**
- Modify: `docs/operations.md` (fleet table ~line 26, the day-2 command table ~line 487, the cutover note), `README.md:24`, `AGENTS.md` (the `lobby -> papermc` line), `docs/operations.md` §6 runbook
- Test: the existing `tests/test_pve_scripts.py` render suite still passes; no new test

- [x] **Step 1: Rewrite the fleet tables** in `README.md` and `docs/operations.md` for lobby `fabric`, knighted `papermc`, survival `fabric`, neoforge `neoforge`, and add the server-type column value to the operations table.
- [x] **Step 2: Add the rig to the command reference** (`python3 scripts/fleet/prove-images.py`, laptop, "stops the canary's own container for its run; refuses if anyone is playing") and the reset line `podman volume rm prove-<image>` on the node.
- [x] **Step 3: Write the cutover steps** into `docs/operations.md` where the proxy/lobby cutover lives: redeploy lobby, **`systemctl --user restart lobby.service`**, check fabric loaded, then create 202–204 in the order `15-ensure-data-disks.sh` → deploy → `20-create-nodes.sh` headers give, then run the rig against `stable` before the next promotion.
- [x] **Step 4: Update `AGENTS.md`** where it says `WORKLOADS` maps `lobby -> papermc`, and record that per-node plugin sets are now in scope (they amend "No per-node plugin divergence in v1" in `docs/superpowers/specs/2026-11-26-fleet-plugin-gitops-design.md:31`).
- [x] **Step 5: Full suite green; commit** `docs(fleet): the new node table, the proof rig, and the lobby cutover`

---

# Task 5: one image per server (the amendment)

Manifest design: see the spec's *Amendment (2026-12-01)*. Every entry in
`containers/images.json` becomes a server — `lobby`, `knighted`, `survival`, `neoforge`,
`velocity` — declaring `"type": "<base>"`, which names `containers/<base>/Dockerfile` and the
base's build args. A server's image reference is its own name.

**Files:**
- Modify: `containers/images.json` (split `papermc`→`knighted`, `fabric`→`lobby`+`survival`; add `type` to every entry)
- Modify: `scripts/fleet/nodes.py` (`ServerType.base` replaces `.image`; `limits_for_type`), `tasks/gameserver.py` (a node's image is the node), `scripts/fleet/prove-images.py` (game images = entries whose type is a game type)
- Modify: `scripts/resolve_plugins.py` (resolve by base), `scripts/ci_gate.py` (a `type` must name a Dockerfile), `.github/workflows/containers.yml` (`file: containers/<type>/Dockerfile`)
- Test: `tests/test_node_lists_agree.py`, `tests/test_manifest.py`, `tests/test_nodes_table.py`, `tests/test_prove_images.py`, `tests/test_resolver.py`, `tests/test_verify_plugins.py`, `tests/test_gameserver_deploy.py`, `tests/test_ci_gate.py`

**Interfaces:**
- Consumes: nothing outside this repo.
- Produces: `nodes.ServerType(base: str, memory: str, java_memory: str)`; `nodes.limits_for_type(server_type: str) -> ServerType`; `prove_images.game_images(manifest) -> list[str]` (server names, in manifest order); manifest key `type` on every entry (the workflow reads it).

- [x] **Step 1:** `nodes.py` — `ServerType.base` (the Dockerfile dir and server family), `limits_for_type()` beside `limits_for()`, and the docstring line that a server's image is named for the server. Update `tests/test_nodes_table.py` (limits compare as `(base, mem, heap)`) and keep `test_every_declared_type_is_built_and_used` asserting every declared base is used by a node — now also checked against the manifest in Task 6's guard.
- [x] **Step 2:** `containers/images.json` — rename `papermc`→`knighted` and `fabric`→`lobby`, add `survival` as a copy of `lobby` at `26.3-0.20.1-p1`, add `"type"` to all five entries (`knighted: papermc`, `lobby`/`survival: fabric`, `neoforge: neoforge`, `velocity: velocity`). Keep every plugin pin byte-identical to what it replaced; `knighted` keeps the `-p4` series, `lobby` the `-p3`.
- [x] **Step 3:** Extend `tests/test_node_lists_agree.py` with the manifest as a seventh node list: every node has an entry, every entry names a node or is `velocity`, each entry's `type` equals `NODE_TYPES[node]`, and two servers sharing a base declare identical pins (url+sha256+install_as) for every plugin they both declare, plus the same base args. Write it before Step 4's code changes and after Step 2 so it fails on the missing `type` keys first.
- [x] **Step 4:** `scripts/resolve_plugins.py` — resolve with the entry's `type` where it used `image["name"]` (`LOADERS` is keyed by base); `--only` keeps naming a server, and its help says so. Run `uv run python scripts/resolve_plugins.py --check`; expect the same verdict as before the change (nothing actionable) and no network needed for `--dry-run` of a single server.
- [x] **Step 5:** `scripts/ci_gate.py` — one new rule: an entry whose `type` has no `containers/<type>/Dockerfile` is refused, naming the path. Test in `tests/test_ci_gate.py` both ways (a `type` with no Dockerfile errors; a valid one does not).
- [x] **Step 6:** `.github/workflows/containers.yml` — `file: containers/${{ matrix.image.type }}/Dockerfile`, and one comment line saying a server image is its base's Dockerfile with the server's plugin triples.
- [x] **Step 7:** `tasks/gameserver.py` — the node's image is the node: drop the manifest-name lookup for the reference, keep `expected-plugins.<node>.txt` and `verify-plugins --image <node>`. Update `tests/test_gameserver_deploy.py` (the expected-list file and `fleet-verify` unit name the node, and the OPanel firewall rule follows the node's own entry: `lobby` opens 3000, `knighted` closes it).
- [x] **Step 8:** `scripts/fleet/prove-images.py` — `game_images` returns the manifest entries whose `type` is in `SERVER_TYPES` (no `velocity` literal), and `prove()` takes limits from the entry's type. Update `tests/test_prove_images.py`: the proved set is the four servers, a `type` no server uses is not proved, and the limits assertion follows each server's type.
- [x] **Step 9:** `uv run pytest -q` green; `bash tests/test_plugin_seed.sh`, `tests/test_promote.sh`, `tests/test_create_nodes_render.sh` green. Commit `feat(containers): one image per server, each with its own plugins`.

# Task 6: document the per-server build

- [x] `containers/README.md`: the manifest is per **server**, `type` names the base Dockerfile, two servers of one base are two images sharing layers; the bump bot resolves per server.
- [x] `docs/operations.md`: §1 registry line (`pumpkin-fleet/<server>`), §4.2/§4.3 diagrams (`knighted` converges on `stable-next`; promote names a server), §5.1/§5.2 (a plugin bump touches one server's entry; `--only <server>`), §5.5/§5.6 (promote and roll back per server — four digests, four dispatches), §6 rows for `resolve_plugins.py --only <server>` and `verify-plugins.py --image <server>`, §5.13 (the rig proves server images).
- [x] `AGENTS.md`: replace the "mechanism is not decided" scope note with the decision and its consequence for `images.json`.
- [x] Full suite green; commit `docs(containers): how a per-server image is built, promoted and verified`.

## Status (2026-12-01)

Every step above is done and `uv run pytest -q` is green (307 passed) with one known
exception inherited from the edge work: `tests/test_fleet_scripts.py` still fails
shellcheck on `35-create-edge.sh` and `40-deploy-edge.sh` (SC1007 etc.), unrelated to
this plan.

Verified beyond the unit suites: `scripts/resolve_plugins.py --check` against the real
upstreams, which is the only place `base_of()` meets the network. It resolved `lobby` and
`survival` independently through the `fabric` base and reported `fabric-api
0.167.0+26.3 -> 0.168.0+26.3` for both, so a bump PR is pending by design and nothing was
bumped here.

Not done here, because it is operator work on pve3: the `lobby` papermc -> fabric cutover
(operations.md §5.3) and seeding `pumpkin-fleet/<server>:stable` for the four new names
before their first deploy.

## Live rollout record, 2026-12-02 (Tasks 5–6 executed on pve3)

`202 knighted`, `203 survival`, `204 neoforge` created at their node-table shapes (`204` at 8192 MB
after the `MEM_MB_NEOFORGE` fix); each first deploy formatted a blank `pool/mcdata/<node>`; all four
game nodes end `active`, `fleet-verify` `ok`, answering a status ping, 0 players.

Sequence that actually ran, in order:

1. `20-create-nodes.sh --only knighted --only survival --only neoforge`, then poll ssh.
2. `gh workflow run containers.yml -f image=<lobby|knighted|survival>` — force-builds, because the
   matrix for the split's own push was empty: its `tests` job was red on shellcheck (spike-notes §29).
3. One promote dispatch per server to seed `stable` on the new names (a digest retag, no build).
   Checked against the registry afterwards, not assumed: for all five servers `:stable` and the
   manifest-pinned version tag are **the same digest** —

   ```
   knighted  26.3-258-p4      2ef2465f   lobby   26.3-0.20.1-p3  62f43629
   survival  26.3-0.20.1-p1   6744d680   neoforge 26.2.0.95-p1   8719e2b2
   velocity  4.3.1-45-p2      8de62a96
   ```

   and every node runs `pumpkin-fleet/<node>:stable` answering with that version (26.3 ×3, 26.2, 4.3.1).
   The registry also holds `neoforge:26.3.0.115` and `velocity:4.3.1-45{,-p1}`: tags from earlier builds,
   promoted by nothing, so an unqualified "the newest tag upstream" is not what the fleet is running.
4. `tasks/gameserver.py` per node. `--limit survival,neoforge` is not a selector in pyinfra 3.11
   (nor is `--group`); one host per run.
5. `prove-images.py --channel stable --node neoforge` → 4/4. Run it on `204` rather than the canary:
   `neoforge`'s proof wants 6 g of container inside the VM, and only that VM has the room.
6. `lobby`'s cutover: restart into the new image → crash loop on the Paper world (spike-notes §27) →
   `systemctl --user stop`, `sudo mv world world.paper-pre-fabric` (`sudo`, uid 525287) → start →
   redeploy → `ok`.
7. Proxy: the unit carried the new names, the running proxy did not (spike-notes §28); `tasks/proxy.py`
   now refuses that state, and the live restart converged `velocity.toml`.

Left undone deliberately: no plugin bump PR (the resolver still reports `fabric-api 0.167.0+26.3 →
0.168.0+26.3` for both Fabric servers, and `opanel` has no 26.3 build for Paper or Fabric upstream, so
those pins will read as stale until it does); no NAT, no whitelist, no world backups — the edge list in
`docs/edge-handoff.md` is unchanged and still says nothing is reachable from outside.

## Task 7: delete the canary (operator decision, 2026-12-02)

*"I don't want a minecraft server that is production to run a canary… when a new container is to be
released it should be tested on a temporary machine, cycled between the server types, then deleted."*

- [x] `CANARY_NODE`, `OS_TAG_CANARY`, `FLEET_CHANNEL_CANARY` deleted from `configs/pins.env`;
      `PROVE_CHANNEL=stable-next`, `VMID_PROVE=191`, `IP_PROVE=10.10.10.98`, `MEM_MB_PROVE=8192` added.
      Verified free on pve3 before pinning (`qm status 191` absent, `.98` answers to nothing).
- [x] `render_quadlet.channel_for(node)` → `fleet_channel()`: one channel for every node, so there is
      no code path left that can put a production node on an unreleased build.
- [x] `20-create-nodes.sh` creates every node on `OS_TAG`; its `CANARY_NODE` cross-check is gone and
      `--only prove` is refused instead (the proof VM must not become a node with a zvol).
- [x] `scripts/fleet/45-prove-release.sh`: create → prove every server → destroy, with the destroy in an
      `EXIT` trap, a `fleet-prove` description marker, a fleet-VMID collision guard, and a free-memory
      guard. Tests in `tests/test_fleet_scripts.py` run it against a pve3 made of shell scripts, and
      cover all three of: refuse an unmarked VM, reuse a marked one and destroy it after a failed proof,
      create-then-destroy a fresh one.
- [x] `prove-images.py` defaults to the proof VM, skips the service stop there (there is no unit), still
      stops-and-restores a fleet node when pointed at one, and copies `mc-ping.py` over instead of
      assuming `/usr/local/lib/fleet` exists on a machine that never saw a deploy.
- [x] Live: `knighted` converged to `knighted:stable` (verify `ok`, ping `Paper 26.3`) and rebased from
      `pumpkin-os:latest` to `pumpkin-os:stable`; the container came back after the reboot on its own.
- [x] Docs: operations.md §3 (release flow), §4.2–4.3 (state graphs), §5.5 ("Prove, then promote"),
      §5.13, §6, §7, §9; containers/README.md steps 3 and the tag rules; AGENTS.md; edge-handoff;
      spike-notes §14 corrected (`:latest` follows nothing now).

### What the first real runs taught (2026-12-02, three attempts)

1. **A killed run still destroys the machine.** Attempt one was `kill`ed while polling; its `EXIT` trap
   fired minutes later and deleted VM 191 — after attempt two had *reused* it, so the rig lost its host
   mid-run and read as unreachable servers. Two fixes: `trap 'exit 143' TERM` / `INT` (bash does not run
   an `EXIT` trap on a signal it has no handler for), and a per-VM lock so a second run is refused instead
   of starting under a live one. The lock is `mkdir` + a pidfile, not `flock`: this runs from a laptop
   without `flock(1)`.
2. **`--keep` became the only way a proof VM survives.** The first cleanup destroyed only a VM the run
   created, which leaked a reused VM forever — and "created → cycled → **deleted**" is the requirement, so
   destruction is now the default for created *and* reused, with an `ours` flag set only after the
   `fleet-prove` marker check passes (the refuse path must never fall through to `qm destroy`).
3. **The promote digest is the registry's, not podman's.** `podman image inspect --format
   {{.ImageDigest}}` is not even a valid image field (it errors), and `{{.Digest}}` is the *amd64 manifest*
   inside the index, which `promote.sh` refuses because it compares against a tag's
   `Docker-Content-Digest`. The script now HEADs `:<channel>` on ghcr itself. Measured: for all four
   servers the printed digest equals the registry value checked independently from the laptop.
4. **A fresh VM's host key is unknown, and a rebuilt VM's key is *changed*.** BatchMode ssh fails on both;
   the poll and the rig now use `StrictHostKeyChecking=accept-new`, and the script runs
   `ssh-keygen -R "$IP_PROVE"` first so the second run at the same IP is not blocked by the first's key.
5. **Measured cost: 4 minutes**, not the 10 I budgeted — 10 GiB qcow2 import, 148 s first boot (Ignition
   rebase + reboot), four servers proved one at a time, then the delete.
   `ok knighted / neoforge / lobby / survival … answered in 15-20s, stopped clean`, `all proven: knighted,
   neoforge, lobby, survival`, `191 destroyed`, `qm status 191` → *does not exist*.
