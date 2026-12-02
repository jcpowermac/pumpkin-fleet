# pumpkin-fleet — operator guide

Everything you need to run the fleet: what is running where, how a plugin or an OS update
reaches a machine, and the exact commands for each day-2 job. Read `docs/spike-notes.md`
before fighting anything — it is the symptom-indexed record of everything that already cost
hours. `docs/plan.md` is the deployment checklist; `docs/superpowers/` holds the design specs
and plans this repo implements.

**Two mental models make every command obvious:**

1. **A node is disposable; its world disk is not.** The PVE host owns the world as a ZFS
   volume (`pool/mcdata/<node>`) attached to the VM as a second disk. Destroying the VM
   destroys only the OS disk.
2. **Git is the desired state; the node converges itself.** A merge publishes an image, a
   promote moves a channel tag, and `podman-auto-update.timer` converges the node. You do not
   ssh to ship a plugin.

---

## 1. The fleet

| VMID | Name | IP | Workload | Server type | Image channel |
|---|---|---|---|---|---|
| 201 | `lobby` | 10.10.10.54 | Fabric + OPanel, 3 g / 2 G — the server a player lands on (`PROXY_TRY`) | `fabric` | `stable` |
| 202 | `knighted` | 10.10.10.55 | Paper, 4 g / 2 G heap | `papermc` | `stable` |
| 203 | `survival` | 10.10.10.56 | Fabric + OPanel, 3 g / 2 G | `fabric` | `stable` |
| 204 | `neoforge` | 10.10.10.57 | NeoForge, 6 g / 4 G heap, **8 GB VM** (`MEM_MB_NEOFORGE`) | `neoforge` | `stable` |
| 205 | `velocity` | 10.10.10.52 | proxy, 2 g container / 1 G heap — `scripts/fleet/30-create-proxy.sh` creates it, `tasks/proxy.py` deploys it, **no data zvol** | `velocity` | `stable` |
| 150 | `authentik` (LXC) | 10.10.10.53 | identity: LDAP for node logins, Cockpit | | |
| 190 | `ucore-golden` | 10.10.10.99 | reference VM. **Never clone a booted FCOS VM** (spike-notes §5) | | |

The **Server type** column names the base a node is built from; the node itself pulls
`pumpkin-fleet/<name>` — its own image (`containers/images.json` has one entry per server, and its `type` is
this column). Two servers of one base share the base's layers and differ only in the plugins baked
into them, so `lobby` and `survival` are separate images with separate channels.

**Every game VM is sized from its server type, and a test says so.** `SPIKE_MEM_MB=4096` is the fleet
default and `MEM_MB_<NODE>` overrides it per node — `6144` for `lobby` and `survival`, `8192` for
`knighted`, `10240` for `neoforge` — because the node table gives those types a `5g`/`6g`/`6g`
container, and a `--memory` with less than a gigabyte of VM RAM above it is not a limit: it is the guest
OOM killer standing in for one, and it kills whatever it likes (spike-notes §36, which is how `knighted`
went down). The shapes come from a 100-bot measurement, not from guessing: a Paper server holding 100
players is 4.36 GiB of RSS on a 4G heap and 0.37 of a core, so the heap is the server type's number, the
container gets heap + ~1.5 GiB, and the VM gets a GiB more than the container (capacity doc §12).
`tests/test_node_lists_agree.py::test_every_nodes_container_fits_inside_its_vm` refuses both — a
container ceiling within a gigabyte of the VM's RAM, and a JVM heap within a gigabyte of it — so this
cannot quietly come back; `scripts/fleet/prove-images.py` would also fail the server rather than paper
over it (§5.13).

What runs where is data: `scripts/fleet/nodes.py` maps each node to a **server type**, and the type
names the image and the container limits. A node never names an image, so `lobby` and `survival` —
both `fabric` — cannot drift apart by a memory limit. The names in this table are checked against the
inventory, the two create scripts, the proxy topology and `configs/pins.env` by
`tests/test_node_lists_agree.py`.

Registry: `ghcr.io/jcpowermac/pumpkin-fleet/<image>:<version>` (server images) and
`ghcr.io/jcpowermac/pumpkin-os` (the node OS). There is **no `latest` tag for a server image**
by design, and a version tag is **never re-pushed** — a plugin change publishes a new `-pN`.

Which of these exist on pve3 **today** (2026-11-30, after the fleet was destroyed and rebuilt
one node at a time): `201` and `205`. `202`-`204` are waiting to be created with
`scripts/fleet/20-create-nodes.sh --only <node>`. `qm list` on pve3 is the truth; this table is
the design.

Out of scope and untouchable: the legacy LXC fleet on pve3, VMIDs **100-107**.

---

## 2. Infrastructure: from Proxmox to the container

```mermaid
flowchart TB
  subgraph PVE["pve3 — 172.31.12.99, Proxmox VE, ZFS pool"]
    direction TB
    subgraph HOSTDISK["ZFS"]
      ZVOL["pool/mcdata/NODE<br/>40 GB zvol per game node<br/>host-owned: survives qm destroy --purge"]
      IMG["pool: VM OS images + cloudinit"]
    end
    subgraph LXC["LXC containers"]
      A["150 authentik<br/>10.10.10.53<br/>LDAP + groups (ops)"]
      T["traefik 10.10.10.10"]
      LEG["100-107 legacy fleet<br/>DO NOT TOUCH"]
    end
    subgraph PROXYVM["KVM proxy VM — same uCore OS, no data disk"]
      V205["205 velocity 10.10.10.52<br/>2 cores / 4 GB<br/>/srv/velocity/data on the OS disk"]
    end
    subgraph VMS["KVM game VMs — uCore (FCOS/OSTree), immutable OS"]
      direction TB
      V201["201 lobby 10.10.10.54"]
      V202["202 knighted 10.10.10.55"]
      V203["203 survival 10.10.10.56"]
      V204["204 neoforge 10.10.10.57"]
    end
  end
  GHCR[("ghcr.io<br/>pumpkin-fleet/lobby :stable<br/>pumpkin-fleet/knighted :stable :stable-next<br/>pumpkin-fleet/survival :stable<br/>pumpkin-fleet/neoforge :stable<br/>pumpkin-fleet/velocity :stable<br/>pumpkin-os :stable :latest")]
  GH["GitHub Actions<br/>containers.yml / os.yml / bump-plugins.yml"]
  GIT["this repo<br/>containers/images.json + configs/pins.env"]
  CLIENT["Minecraft client"]

  GIT --> GH --> GHCR
  GHCR -."anonymous pull".-> VMS
  GHCR -."anonymous pull".-> PROXYVM
  ZVOL -."qm set --scsi1 = /dev/zvol/...".-> VMS
  IMG -."import-from=qcow2 (scsi0)".-> VMS
  A -."sssd LDAP bind".-> VMS
  CLIENT -."10.10.10.52:24587 — the only port a player is sent to".-> V205
  V205 -."10.10.10.5x:25565 — Velocity modern forwarding,<br/>signed with one shared secret".-> VMS
```

### Inside one node (all four are identical in shape)

```mermaid
flowchart TB
  Q["~/.config/containers/systemd/NODE.container<br/>quadlet user unit = the desired state"]
  AU["podman-auto-update.timer (user)<br/>AutoUpdate=registry"]
  M["/etc/systemd/system/var-srv-NODE-data.mount<br/>What=/dev/disk/by-id/FLEET_DATA_DEV<br/>Before=user@1000.service<br/>ConditionPathIsMountPoint on the container"]
  ZVOL["/dev/zvol/pool/mcdata/NODE (scsi1)"]
  DATA["/srv/NODE/data  ->  bind mount /data in the container"]
  C["podman container NODE<br/>rootless, uid 1000, --init, stop-timeout 60<br/>ghcr.io/.../IMAGE:CHANNEL<br/>memory limit + JAVA_MEMORY from tasks/gameserver.py"]
  FW["firewalld: 25565 open, 3000 only if the image ships OPanel"]
  V["fleet-verify.timer -> verify-plugins.py<br/>/run/fleet-verify.status"]
  R["fleet-reboot.timer -> reboot-gate.py<br/>REBOOT_ONCALENDAR, default Sun 05:00"]
  S["/etc/fleet/expected-plugins.IMAGE.txt<br/>what this image is supposed to have loaded"]
  OS["pumpkin-os (rpm-ostree, AutomaticUpdatePolicy=stage)"]

  Q --> C
  AU -."pulls the channel tag".-> C
  ZVOL --> M --> DATA --> C
  C --> FW
  C --> V
  S --> V
  OS --> R
  V --> R
```

The container unit is **transient** (a quadlet generator unit): it is never `systemctl enable`d.
Boot starts come from its `[Install] WantedBy=default.target` on every `daemon-reload`.

---

## 3. Control plane: how a change reaches a machine

```mermaid
flowchart LR
  subgraph LAPTOP["laptop (this repo)"]
    M["containers/images.json<br/>one entry per server: type + version + sha256 + plugins"]
    R["scripts/resolve_plugins.py<br/>--check / --dry-run / --bump"]
  end
  subgraph CI["GitHub Actions"]
    G["scripts/ci_gate.py<br/>refuses any change that would re-push a published version tag"]
    B["build + push<br/><server>:VERSION-pN and :stable-next"]
    P["promote job (workflow_dispatch)<br/>scripts/promote.sh"]
    BOT["bump-plugins.yml (cron, Wed 06:00)<br/>opens the bump PR, gates itself"]
  end
  subgraph REG["ghcr.io"]
    SN[":stable-next unreleased"]
    ST[":stable fleet"]
    VS[":VERSION-pN immutable"]
  end
  subgraph PROOF["throwaway VM (191)"]
    PV["45-prove-release.sh: create, boot every server image in it,<br/>status-ping each, destroy it"]
  end
  subgraph NODES["nodes — every one on stable"]
    N201["201 202 203 204 205"]
  end
  M --> R --> M
  M --> G --> B --> VS --> SN
  BOT --> M
  SN --> PV
  PV -."the digests it proved -> promote dispatch".-> P
  P --> ST
  ST -."podman-auto-update.timer".-> N201
```

No node pulls `:stable-next`: it exists so a build can be proven without putting a player in front of
it. The OS image has the same shape — BlueBuild (os.yml, daily) publishes `pumpkin-os:latest` and
**nothing follows it**; `pumpkin-os:stable` moves when a human dispatches os.yml with the digest, and
the nodes rebase onto `:stable`.

---

## 4. State graphs

### 4.1 A node's life

```mermaid
stateDiagram-v2
  [*] --> Absent
  Absent --> Created: 20-create-nodes.sh (import qcow2, own Ignition)
  Created --> FirstBoot: static IP, uCore rebase, reboot
  FirstBoot --> Pinned: rebase to pumpkin-os:stable
  Pinned --> Deployed: pyinfra tasks/gameserver.py
  Deployed --> Refused: no FLEET_DATA_DEV, or data present but not mounted
  Refused --> Deployed: set the pin / run 25-migrate-data.sh
  Deployed --> Mounted: NODE-data.mount active on the zvol
  Mounted --> Running: quadlet user unit starts the container
  Running --> Converged: podman pulls the channel tag, replaces the container
  Converged --> Running: stop --time 60, rm, start (a world flush is not SIGKILLed)
  Running --> Verified: fleet-verify.timer -> ok in /run/fleet-verify.status
  Converged --> Verified
  Verified --> Running: weekly OS stage, reboot only in the gate window
```

### 4.2 A plugin change

```mermaid
stateDiagram-v2
  [*] --> Declared: add name + source + mc to that server's entry in containers/images.json
  Declared --> Resolved: resolve_plugins.py --dry-run (URL + sha256 from hangar/modrinth/github)
  Resolved --> PR: bump bot or a human commit
  PR --> Built: ci_gate passes -> image VERSION-pN, plugins baked in the plugins stage with sha256sum -c
  PR --> Rejected: gate refuses a re-pushed version tag or a dropped -pN
  Built --> Proven: 45-prove-release.sh boots it in a throwaway VM with the other three, then deletes it
  Proven --> Promoted: promote dispatch with that digest -> stable
  Proven --> Abandoned: never promoted, stable never moved
  Promoted --> Fleet: that one server's node converges on stable (channels are per server)
  Promoted --> RolledBack: promote an older published digest
```

`stale: true` / `note:` on a plugin mean *the pin did not move* — the resolver clears them when it
resolves a newer compatible artifact. Only hangar and modrinth pins get them now: for a GitHub release
the Minecraft version in an artifact name is the **minimum** game version it runs on (OPanel's release
page says so), so `opanel-fabric-26.1-…jar` on a 26.3 server is compatibility, not staleness, and a
release whose every jar demands a newer game is a refusal instead of a flagged pin.

### 4.3 Promote and roll back (the only two ways a channel moves)

```mermaid
stateDiagram-v2
  [*] --> Published: merge built <server>:VERSION-pN and moved its stable-next
  Published --> Proven: 45-prove-release.sh cycles every server through a VM it then deletes
  Proven --> Promote: gh workflow run containers.yml -f image=<server> -f digest=sha256:...
  Promote --> Stable: promote.sh found that digest under a published tag, retagged stable to it
  Promote --> Refused: digest matches no published tag of that server
  Stable --> RolledBack: same dispatch with an older version tag's digest
  RolledBack --> Stable
  Published --> ForceBuild: dispatch with image only, no digest (rebuild after a Dockerfile-only fix)
  ForceBuild --> Published
```

Rollback is **promote-only**. Merging a revert onto a `-pN` that ghcr already published would
re-push that tag with new bytes, so `ci_gate.py` refuses it: revert forward as a new `-pN`, or
promote the old digest.

A promote moves **one server's** channel. `knighted:stable` moving does not touch `lobby`,
`survival` or `neoforge`, so a fleet-wide plugin bump is one dispatch per server — after §5.13 has
proved each of them on real hardware.

### 4.4 OS updates and the reboot gate

```mermaid
stateDiagram-v2
  [*] --> Staged: AutomaticUpdatePolicy=stage (rpm-ostree stages, does not apply)
  Staged --> Applied: reboot applies the staged deployment
  Applied --> Answered: reboot-gate.py runs mc-ping.py against the node's own server
  Answered --> Reboot: silence (the server is not answering) AND inside REBOOT_ONCALENDAR window
  Answered --> NoReboot: the server answered — including an answer the gate could not parse
  NoReboot --> Staged
  Reboot --> Staged
```

`mc-ping.py` exit 2 means *answered with an unparseable payload*, which is deliberately **not**
"unreachable": a malformed status never authorizes a reboot. Only genuine silence does.

### 4.5 The world disk, and the rebuild order

```mermaid
flowchart TB
  A["15-ensure-data-disks.sh --dry-run<br/>create pool/mcdata/NODE, attach as scsi1"]
  B["read the guest device name: ssh core@&lt;ip&gt; ls /dev/disk/by-id"]
  C["set FLEET_DATA_DEV in configs/pins.env, commit"]
  D["deploy: tasks/gameserver.py<br/>writes var-srv-NODE-data.mount, formats only a blank zvol,<br/>REFUSES a tree that is data but not mounted"]
  E["25-migrate-data.sh NODE on the node as root<br/>stop the server, copy, diff -r verify, rename the old tree to data.pre-zvol"]
  F["re-deploy: the mount is live, the container starts on the zvol"]
  G["20-create-nodes.sh<br/>pre-flight proves migration for every VM it would destroy"]
  A --> B --> C --> D --> E --> F --> G
  D -."refusal: pin unset or the device is foreign".-> X["nothing written; the run aborts"]
  G -."refusal: migration not proven over ssh".-> Y["the whole run refuses, naming every unproven VM"]
```

`data.pre-zvol` is never deleted by the migration script. There is no `rm` in it.

uCore ships `/srv` as a symlink to `var/srv`, and a `.mount` unit refuses a mount point that
resolves through a symlink ("Mount path … is not canonical"), so the mount, the quadlet's
`Volume=` and its `ConditionPathIsMountPoint` all name the canonical `/var/srv/<node>/data`
(`SRV_ROOT` in `configs/pins.env`) — and since systemd derives a `.mount`'s filename from
`Where=`, the unit is `var-srv-<node>-data.mount`. `/srv/<node>/data` still reaches the same
directory, so the runbooks and a container bind keep working.

---

## 5. Day-2 runbooks

### 5.1 Add or update a plugin

```bash
uv run python scripts/resolve_plugins.py --dry-run          # what would change, nothing written
uv run python scripts/resolve_plugins.py --bump --only knighted   # one server's entry (default: all)
uv run python scripts/resolve_plugins.py --check            # CI's form: non-zero if the manifest is stale
git diff containers/images.json                             # read it like a review
```

Then bump the image version's `-pN` (e.g. `26.3-258-p2` -> `26.3-258-p3`) in the same edit —
that is what makes the artifact new. Sources accepted: `hangar`, `modrinth`, `github`, `manual`.
A plugin with no compatible release stays declared with `stale: true` + a `note`.

### 5.2 The bump bot

`bump-plugins.yml` runs weekly (Wed 06:00), resolves everything, and opens a PR with the diff
and the reason. It gates itself (a GITHUB_TOKEN-authored PR does not trigger `pull_request`
workflows, so the bot runs `ci_gate.py` in its own job) and exits 0 (nothing newer) or 2 (PR
opened or a resolution problem). A PR you merge is a bump you reviewed.

### 5.3 Deploy / converge a node

```bash
uv run pyinfra inventory/hosts.py --limit knighted tasks/gameserver.py   # one node
uv run pyinfra inventory/hosts.py --limit game_nodes tasks/gameserver.py  # all four (--group is not a pyinfra 3 flag)
uv run pyinfra inventory/hosts.py tasks/ping.py                          # connectivity gate
```

The deploy is idempotent and it is the applicator: the quadlet unit, the mount unit, the
expected-jar file, firewall ports, cockpit visibility drop-ins, the verify and reboot units, and
`podman-auto-update.timer`. It **refuses** rather than guessing a disk.

**Changing what type of server a node is** (edit `NODE_TYPES` in `scripts/fleet/nodes.py`) needs one
thing the deploy will not do for you: a *restart*. The node's plugins do not move with the type —
they live in the node's own entry in `containers/images.json` — so switching `lobby` from `fabric` to
`papermc` also means giving that entry a Paper plugin set (a `type` with no
`containers/<type>/Dockerfile` is refused by `ci_gate.py`). `systemctl --user start` is a no-op on a
running unit, which is what keeps every redeploy from bouncing a live server, so the new image would sit in
the unit while the old type kept serving. The deploy now catches that and refuses, naming the
command:

Before the first deploy of a name ghcr has never served (`pumpkin-fleet/lobby:stable` after a rename
or a split), seed that channel: dispatch `containers.yml` with `image=<server>` plus the digest of its
published version tag — a retag, no rebuild (`containers/README.md` step 5). A deploy that pulls a tag
that does not exist fails on the pull, not silently.

```bash
uv run pyinfra inventory/hosts.py --limit lobby tasks/gameserver.py        # refuses, by design
ssh core@10.10.10.54 'systemctl --user restart lobby.service'
uv run pyinfra inventory/hosts.py --limit lobby tasks/gameserver.py        # now converges
python3 scripts/mc-ping.py 10.10.10.54 25565                               # and answers
```

A server type change reuses the node's data dir, and most of the old type's leftovers are inert
rather than removed: a Paper node turned Fabric keeps its `plugins/` (93 MB of jars Fabric never
loads) and its `spigot.yml`. Permissions and panel state that live under `plugins/` (`LuckPerms`,
OPanel's paper jar) do **not** carry over — Fabric reads `mods/` and `config/`, so expect to re-add
operators.

**One leftover is not inert: the world.** Measured on `lobby`, 2026-12-02 — the Fabric server took the
Paper world and died at startup in a crash loop that never opened the port, so the deploy failed on
the port wait:

```
Failed to load datapacks, can't proceed with server load
java.util.concurrent.ExecutionException: java.lang.IllegalStateException: Overworld settings missing
```

Move the worlds aside before starting the new type — `world`, `world_nether`, `world_the_end` — and
the new server generates its own. It needs `sudo`: the data dir is owned by the *container's* uid as
the host sees it (a subuid such as `525287`), so `core` cannot rename anything inside it.

```bash
ssh core@<node-ip> 'systemctl --user stop <node>.service; cd /var/srv/<node>/data \
  && for d in world world_nether world_the_end; do [ -d "$d" ] && sudo mv "$d" "$d.<old>-pre-<new>"; done'
```

Nothing in this repo deletes a world: the directories set aside are yours to wipe (or the whole zvol,
`zfs destroy pool/mcdata/<node>`) once you are sure.

### 5.4 Verify a node

```bash
uv run pyinfra inventory/hosts.py --limit game_nodes tasks/verify.py
```

Fails the run if any node's verdict is not `ok`, or if the node's expected-jar file no longer
matches `containers/images.json` (which `podman-auto-update.timer` can move long after a
deploy). On the node itself: `cat /run/fleet-verify.status`, `systemctl status fleet-verify.service`.

The proxy is in the same net since it started carrying the Via* suite —
`uv run pyinfra inventory/hosts.py --limit velocity tasks/verify.py`, whose status file says
`missing: ViaVersion.jar` if a proxy bump failed to load.

### 5.5 Prove, then promote

Nothing reaches a node without a proof run first, and the proof does not happen on a node. One script,
one throwaway VM, every game server image in it:

```bash
scripts/fleet/45-prove-release.sh        # create 191 → boot every server at :stable-next, one at a
                                         # time, status-ping each, stop each → destroy 191
```

It prints a ready `promote` dispatch per server, with **the digest ghcr serves for `:<channel>`** — ask
the registry, not the machine that ran it: `podman image inspect --format '{{.Digest}}'` returns the
amd64 manifest *inside* the multi-arch index, and `promote.sh` accepts only a `Docker-Content-Digest` it
can find on one of the image's published tags, so the podman number is refused. Channels move one server
at a time, so a fleet-wide bump is one dispatch per server:

```bash
gh workflow run containers.yml -f image=knighted -f digest=sha256:<digest>
# ... and once each for the servers you proved: image=lobby, image=survival, image=neoforge
```

Same shape for the OS: `gh workflow run os.yml -f digest=sha256:<latest's digest>` — and since nothing
follows `:latest`, that dispatch is the only way an OS build reaches the fleet.

**What the proof VM is.** `VMID_PROVE` (191) at `MEM_MB_PROVE` (8192 MB — the biggest server type's
container fits with headroom), built from the same qcow2 and Ignition as a node, and deliberately **no
scsi1, no zvol, no data dir**: it has nothing to lose, which is what makes destroying it unconditional
and safe. It is deleted on the way out **whether this run created it or found it waiting** — the destroy
sits in an `EXIT` trap with `INT`/`TERM` handlers, so Ctrl-C still deletes it and a proof that fails
halfway still ends in a removed machine. `--keep` is the only thing that leaves one up, and it is what
makes the next run cheap: a first boot rebases onto the OS tag, 2½ minutes on a warm pve3 and far more
on a cold ghcr cache. `--recreate` pays that cost on purpose; `--channel stable` re-proves the promoted
set (after a rollback, or to check the fleet on demand). A reused VM is re-polled for the deployment the
template asks for, so no run proves images on an OS it did not ask about.

Four refusals protect the fleet: a `VMID_PROVE` that names a fleet VM; a VM at that ID whose
`description:` is not `fleet-prove` (that marker is the only thing between a mistyped pin and
`qm destroy` of a production node); a pve3 without room for another 8 GB guest; and a second concurrent
run, refused rather than queued — every run destroys the machine, so two runs on one VM makes the
survivor report the images it was booting as failures.

**Which digest is each channel, actually.** A tag list cannot answer this and neither can a node: `stable`
is a name someone moved, and the registry keeps old version tags forever (`neoforge:26.3.0.115` and
`velocity:4.3.1-45` sit in the registry promoted by nothing). Compare digests against the manifest —
`stable` must equal the pinned version tag, which is the whole meaning of "the fleet runs what git pins":

```bash
for s in knighted lobby survival neoforge velocity; do
  v=$(jq -r --arg n "$s" '.[]|select(.name==$n).version' containers/images.json)
  t=$(curl -s "https://ghcr.io/token?scope=repository:jcpowermac/pumpkin-fleet/$s:pull" | jq -r .token)
  d() { curl -s -o /dev/null -D - -H "Authorization: Bearer $t" \
        -H 'Accept: application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.docker.distribution.manifest.v2+json' \
        "https://ghcr.io/v2/jcpowermac/pumpkin-fleet/$s/manifests/$1" | tr -d '\r' \
        | awk 'tolower($1)=="docker-content-digest:"{print substr($2,8,8)}'; }
  printf '%-9s %-14s stable=%s %s=%s\n' "$s" "$v" "$(d stable)" "$v" "$(d "$v")"
done
# knighted  26.3-258-p4    stable=2ef2465f 26.3-258-p4=2ef2465f      <- equal: seeded or promoted
# neoforge  26.2.0.95-p1   stable=8719e2b2 26.2.0.95-p1=8719e2b2
```

Unequal digests mean either a promotion moved `stable` (expected, that is the job) or the seeding went to
the wrong digest (fixed by another promote dispatch). What a node runs is the digest it knows:
`ssh core@<ip> "podman inspect --format '{{.ImageDigest}}' <node>"`.

### 5.6 Roll back

`gh workflow run containers.yml -f image=<server> -f digest=sha256:<digest of an older published
version tag>`.
Nothing else to do: the node converges on `stable` on its own timer. A digest that is not one
ghcr already serves for that server is refused by design. Roll back one server, not the fleet: each
channel moves on its own.

A release that fails the proof needs no rollback: `stable` never moved. To stop `stable-next` pointing
at it while you fix things, move that channel instead — `-f target_tag=stable-next`. That input is the
only supported way to move a channel tag — the
gate refuses to re-publish reverted content, so without it the lever would be a laptop
`docker buildx imagetools create` against the registry.

To rebuild a server whose manifest entry did not change (a base Dockerfile fix), dispatch with
`image` only and no `digest` — that force-rebuilds and re-publishes the version tag, which is a
human decision, not something CI does on its own. A base is shared, so fix `fabric` and rebuild both
`lobby` and `survival`.

### 5.7 Give a node its world disk (once per node)

Follow §4.5 exactly, in that order. Fleet state measured 2026-12-02: all four game nodes exist and
their worlds are on their zvols (`/var/srv/<node>/data` is a mountpoint on each); `202`-`204` were
created on 2026-12-02, so their first deploy formatted a blank zvol rather than migrating anything.

### 5.8 Migrate an existing world

```bash
ssh core@10.10.10.54 "systemctl --user stop lobby.service"        # stop the server first
scp scripts/fleet/25-migrate-data.sh scripts/fleet/mount.py core@10.10.10.54:/tmp/
ssh root@10.10.10.54 "bash /tmp/25-migrate-data.sh --dry-run lobby"
ssh root@10.10.10.54 "bash /tmp/25-migrate-data.sh lobby"
```

It reads the device out of the `.mount` unit the deploy installed; it refuses a running server;
it verifies with `diff -r --no-dereference` before it renames the old tree to
`/srv/lobby/data.pre-zvol`; it never deletes that copy.

### 5.9 Rebuild a node (or the whole fleet)

```bash
scripts/fleet/20-create-nodes.sh --render-only    # review the Ignition, no pve3 contact
scripts/fleet/20-create-nodes.sh                  # pre-flight proves migration for every VM
```

`qm destroy --purge` removes `scsi0` and leaves `pool/mcdata/<node>` alone — that is the whole
point of the second disk. The script refuses the entire run if it cannot prove, over ssh, that a
VM's data has actually been migrated (`mountpoint -q /srv/<node>/data` or a `data.pre-zvol`), and
an unreachable host is treated as unproven, not absent.

### 5.10 Cockpit and logins

Nodes accept an authentik LDAP user via sssd (`docs/ldap-handoff.md`). Cockpit sees the
rootless container only in a **privileged** session: the deploy installs
`/etc/sudoers.d/cockpit-fleet` and `/etc/polkit-1/rules.d/60-cockpit-ops.rules` for the `ops`
group. After changing either, elevate and **reload Cockpit** (spike-notes §16).

### 5.11 Velocity: proxy a node, undo it, rotate the secret

One proxy (VM 205) in front of the game nodes, Velocity **modern forwarding**, and one shared
secret. `configs/pins.env` decides who is behind it (`PROXY_NODES`), so every recipe below is a
pin line plus deploys — nothing is hand-edited on a node.

**The proxy owns version translation.** ViaVersion, ViaBackwards and ViaRewind ride in the
`velocity` image and on no backend (`containers/README.md`), so an old-protocol client reaches a
server *through* 205 or not at all. Two edges of that: a node reached on its own 25565 runs only
what its image ships, which for a backend is no translation at all; and through the proxy the floor
is **1.13**, not 1.7 — `modern` forwarding signs identity with a login custom payload, which starts
at 1.13, and ViaVersion refuses anything older (measured, `docs/spike-notes.md` §30). A client
version you want to admit therefore has to come through the proxy.

**Proxy a node.** Add its name to `PROXY_NODES` in `configs/pins.env`, commit, deploy it, then
run the checklist in `docs/superpowers/plans/2026-11-30-velocity-integration.md` §Task 10. The
deploy restarts the container when the unit's `Environment=` lines changed (it has to: `start` is a
no-op on a running unit — spike-notes §32), so `online-mode` flips on that deploy; confirm with


A **proxied backend still enforces its own whitelist**: Velocity has none (no `whitelist` key in `velocity.toml`), so a backend with `white-list=true` and an empty `whitelist.json` kicks every player the proxy authenticates and routes to it (measured, spike-notes §35). Whitelisting is per backend, or you gate at the proxy with a plugin.
`podman exec <node> printenv VELOCITY_SECRET`, not by grepping the unit file:

```bash
uv run pyinfra inventory/hosts.py --limit knighted tasks/gameserver.py
python3 scripts/mc-ping.py 10.10.10.52 24587      # through the proxy
ssh core@10.10.10.55 'grep -E "^online-mode=" /srv/knighted/data/server.properties'
```

**Change the topology** (rename a node, add one, change `PROXY_TRY`) and the proxy needs a
*restart*: Velocity converges `[servers]`/`try` into its own `velocity.toml` once, when it starts, so
a deploy that rewrites the unit leaves the running proxy serving the old names — green, answering on
24587, and routing to backends that no longer exist. Measured on 205 after the node rename: the unit
said `knighted`/`survival`, the config still said `plugins`/`vanilla`. The deploy now catches it and
refuses, naming `systemctl --user restart velocity.service` (a proxy restart drops every connected
player, so it stays the operator's call).

A listed node **refuses to deploy** when the proxy's secret cannot be read (`tasks/gameserver.py`
says so and starts nothing). That is deliberate; fix the proxy, not the refusal. The secret
itself is pushed as one `Environment=` line in the node's quadlet unit and never printed.

A proxied node's **first boot on a fresh volume** boots once more than you expect: the file that
holds the secret belongs to the server (or its mod), which writes it only after it has run, so
the first boot keeps `online-mode=true` and the container restarts into the converged config.
~20 s, one `RestartCount`, and the log says why (spike-notes §18).

**Roll a node back.** Remove the name from `PROXY_NODES`, commit, redeploy — **and then set
`online-mode=true` in `/srv/<node>/data/server.properties` by hand**:

```bash
ssh core@<node-ip> 'sed -i "s/^online-mode=.*/online-mode=true/" /srv/<node>/data/server.properties'
ssh core@<node-ip> 'systemctl --user restart <node>.service'
```

The converge deliberately never rewrites the config of a node the fleet has taken out of the
proxy: your edits are yours, so the stale `online-mode=false` — and the old secret sitting in
`config/paper-global.yml` or `config/FabricProxy-Lite.toml` — survive a rollback. A rolled-back
node is unprotected until you make that edit.

**Rotate the forwarding secret.** The secret is generated once on the proxy and read from there
by every proxied node, so a rotation is a delete and a redeploy of everything that holds a copy:

```bash
ssh core@10.10.10.52 'rm /srv/velocity/data/forwarding.secret'
uv run pyinfra inventory/hosts.py --limit velocity tasks/proxy.py
uv run pyinfra inventory/hosts.py --limit <node> tasks/gameserver.py   # for every name in PROXY_NODES
```

Until the last deploy finishes, that node's players are kicked: the proxy signs with the new
secret and the backend still checks the old one.

**The proxy's VM was rebuilt.** `qm destroy 205 --purge` takes `velocity.toml` and the secret
with the OS disk — 205 has no data zvol by design, because there is no world to keep there.
`30-create-proxy.sh` therefore refuses to destroy it. After a rebuild the secret is regenerated,
so redeploy every node in `PROXY_NODES`; until you do, every player is kicked with *invalid
forwarded data* and the proxy's log fills with per-attempt refusals.

**What protects a proxied node** is the forwarding secret: a client that connects straight to
`10.10.10.5x:25565` is rejected by the backend's forwarding check (Paper says
`Invalid velocity message received`). A direct **status** ping still answers — that endpoint is
unauthenticated by design, and closing the port is a firewall/NAT decision that lives outside
this repo. `python3 scripts/mc-ping.py <node-ip> 25565` answering is not a finding.

```bash
python3 scripts/mc-ping.py 10.10.10.52 24587                     # the proxy itself
sed -n "/^\[servers\]/,/^\[/p" /srv/velocity/data/velocity.toml   # the routing the pins produced
```

### 5.12 The panel (OPanel)

Every game server upstream builds a jar for carries OPanel (`knighted`, `lobby`, `survival`), so the
deploy opens **3000/tcp** on those nodes and closes it where there is no panel (`neoforge`, whose OPanel builds declare a closed MC range that stops below this
node's 26.2 — the filename is only a minimum; see `containers/README.md`). `tasks/gameserver.py` derives that from
`containers/images.json`, so the port is never a separate decision.

    sudo firewall-cmd --list-ports                    # 25565/tcp 3000/tcp on a panelled node

**The panel is unauthenticated on the LAN** until Traefik and authentik sit in front of it: anyone
who can reach 10.10.0.0/16 can use it. Treat it as an admin door until then.

First login — the credential is written once, on the world disk:

    cat /srv/<node>/data/opanel/INITIAL_ACCESS_KEY.txt      # world-readable; also in the log
    # log in at http://<node-ip>:3000, then delete it:
    rm /srv/<node>/data/opanel/INITIAL_ACCESS_KEY.txt

Deleting it matters: that file is the admin key, and every snapshot or backup of the data zvol
carries a copy. OPanel asks for the same thing in its startup log
(`podman logs <node> | grep -i initial`).

A **promoted image does not reach a running container through the deploy** — the deploy pulls only
when the image is absent. `podman-auto-update.timer` (user unit, fires 00:01 UTC) is what moves a
node onto a new `stable`. To land a promotion while you are here:

    systemctl --user start podman-auto-update.service   # the same path the timer takes

`systemctl --user start podman-auto-update.`**`service`** — starting the `.timer` only re-arms it, which
looks identical and changes nothing (measured: `LastTriggerUSec` stayed at last night's 00:01).

Then verify with the manifest digest, not podman's image ID, and with what the change was supposed
to do (spike-notes §34):

    podman images --digests --format '{{.Digest}}' ghcr.io/jcpowermac/pumpkin-fleet/<node>:stable
    podman inspect <node> --format '{{.Config.Image}}'      # must be ...:<the channel you promoted>
    podman exec <node> ls /data/plugins                     # the plugin set the new revision declares

### 5.13 The proof rig (what `45-prove-release.sh` runs)

`scripts/fleet/prove-images.py` is the rig: for every game server in `containers/images.json`, boot the
image, confirm a real status ping answers, stop it cleanly, next. The servers share `Network=host` and
all bind `25565`, so one at a time is not a tuning choice. The supported way to run it is the wrapper
(§5.5), which supplies the machine and deletes it afterwards:

```bash
scripts/fleet/45-prove-release.sh --channel stable   # prove the promoted set, on a VM that then dies
python3 scripts/fleet/prove-images.py                # the rig alone, on the proof VM (10.10.10.98)
python3 scripts/fleet/prove-images.py --node lobby   # ... or on a fleet node, whose server it stops
python3 scripts/fleet/prove-images.py --dry-run      # what it would run, touching nothing
```

On a **fleet node** it stops that node's own container for the run and puts it back on the way out
(including when an image fails), and **refuses outright if anyone is playing**; on the proof VM there is
no unit to stop, which is exactly why the proof belongs there. Proof volume per server (`prove-<server>`)
is reused, so a second run boots *on an existing world* — which is what promoting an image does to a
node; reset one with `podman volume rm prove-<server>`. The stopped container is left behind so
`podman logs prove-<image>` is there after a failure. `mc-ping.py` is copied to the machine rather than
assumed installed, so a VM that never saw a deploy still answers. Exit is non-zero if any server failed,
and each line says what happened.

What a pass means: the image runs on this architecture, the server starts, its mods/plugins load far
enough to answer a status query, a world generates, and it shuts down on `SIGTERM` — a server that
cannot is losing world state on every auto-update. What it does **not** cover: the quadlet unit, the
zvol mount or `podman-auto-update.timer`; those are per-node, and deploying the node proves them.
`--memory` and `JAVA_MEMORY` come from the node table, so a limit the hardware cannot hold fails here
rather than at 3am — and `tests/test_node_lists_agree.py` refuses any container limit at or above its
VM's RAM, which is why `neoforge`'s VM and the proof VM are both 8 GB.

Run it before promoting, and after any change to `containers/images.json` that touches a base image.

---

## 6. Command reference

| Command | Where it runs | What it does |
|---|---|---|
| `scripts/resolve_plugins.py [--check \| --dry-run \| --bump] [--only <server>]` | laptop | resolves plugin artifacts from hangar/modrinth/github, computes sha256, rewrites that server's entry in the manifest |
| `scripts/check-base-images.py [-q]` | laptop | pinned vs newest **released** base image for every `FROM` in `containers/`; exit 1 if any can move. Ask it when touching a Dockerfile or when a CVE lands — and never read a registry tag as a release (containers/README.md, AGENTS.md) |
| `scripts/ci_gate.py --base <json> --head <json> [--matrix] [--force-image <name>]` | laptop/CI | refuses unsafe publishes, prints the build matrix |
| `scripts/promote.sh` (env `PREFIX IMAGE DIGEST [TARGET_TAG]`) | laptop/CI | moves a channel tag to a digest ghcr already serves |
| `scripts/render_quadlet.py` | laptop | generates the quadlet, mount, verify and reboot units |
| `scripts/fleet/10-make-template.sh` | laptop | builds the golden reference VM |
| `scripts/fleet/15-ensure-data-disks.sh [--dry-run] [--only <node>]` | laptop | creates missing `pool/mcdata/<node>` zvols, attaches `scsi1` |
| `scripts/fleet/20-create-nodes.sh [--render-only] [--only <node>]` | laptop | (re)creates the game VMs with per-node Ignition; `--only lobby` touches nothing else |
| `scripts/fleet/25-migrate-data.sh [--dry-run] <node>` | **on the node, as root** | moves an existing world onto the zvol, verified |
| `scripts/fleet/30-create-proxy.sh [--render-only]` | laptop | create VM 205 (`velocity`) with the fleet Ignition; **refuses** if the VMID exists |
| `scripts/fleet/mount.py` | imported | by-id device resolution, `needs_format`, the `.mount` unit |
| `scripts/fleet/reboot-gate.py` | node | decides whether a staged OS update may reboot this node |
| `scripts/fleet/verify-plugins.py` | node | compares loaded jars with the image's declared set, writes `/run/fleet-verify.status` |
| `scripts/fleet/35-create-edge.sh [--dry-run]` | laptop | create the edge LXC 106 (unprivileged traefik on `.10`, sha256-verified pinned binary, sshd removed); **never destroys**, and fails unless `unprivileged`/`onboot`/no-`nesting`/no-mount all hold |
| `scripts/fleet/40-deploy-edge.sh [--with-routers] [--staging] [--dry-run]` | laptop | push `configs/traefik/` onto 106, restart-and-verify with rollback (3.8's CLI has no `validate`); the ACME address is read from CT 150, never from the repo |
| `scripts/fleet/proxy.py` | imported | the proxy topology from `configs/pins.env`: bind, `[servers]`, `try`, proxied nodes, the forwarding secret's path |
| `scripts/fleet/45-prove-release.sh [--channel TAG] [--recreate] [--keep] [--dry-run]` | laptop | creates the throwaway proof VM (191), cycles every game server image through it, destroys the VM, prints the promote dispatches (§5.5) |
| `python3 scripts/fleet/prove-images.py [--channel TAG] [--node NAME] [--dry-run]` | laptop | the rig itself: boots and status-pings every server image one at a time (§5.13); on a fleet node it **stops that node's server**, restores it, and refuses if anyone is playing |
| `scripts/fleet/nodes.py` | imported | the node table: each node's **server type**, each type's base and container limits, and the image registry (a server's image is named for the node, so it is not in the table) |
| `scripts/mc-ping.py [host] [port]` | anywhere | real Minecraft status ping; exit 0 answered, 1 silent, 2 unparseable |
| `scripts/spike/*` + `make spike` | laptop | the original single-VM spike; `50-verify.sh` is non-destructive |
| `tasks/gameserver.py`, `tasks/verify.py`, `tasks/ping.py` | laptop via pyinfra | deploy, verify, connectivity |
| `tasks/proxy.py` | laptop via pyinfra | deploy the Velocity proxy on VM 205, generate the forwarding secret |
| `python3 scripts/mc-ping.py <ip> <port>` | laptop | a Minecraft status ping — proves the port answers, nothing about who can log in |
| `gh workflow run containers.yml -f image=<server> [-f digest=...]` | laptop | force-rebuild, or promote/roll back **that server's** channel |
| `gh workflow run os.yml -f digest=...` | laptop | promote/roll back `pumpkin-os:stable` |

### 6.1 The edge (LXC 106): certificates, upgrades, restore

The edge is the only thing in the fleet a stranger can reach. Its container holds no database, no
world and no panel — only `/etc/traefik` (`traefik.yml`, `dynamic/routers.yml`) and, once a challenge
has succeeded, `acme.json`. Losing `acme.json` costs a fresh Let's Encrypt account, a fresh issuance of
every hostname, and a walk into rate limits, so know where it is before you need it. The ACME account
address is not in this repo and not in the config as committed: it lives in `/root/acme-email` on CT 150
and is substituted at deploy time (design:
`docs/superpowers/specs/2026-11-30-edge-day-one-design.md`).

**Verify the edge answers, and with what.** Check from outside the LAN — the split-DNS rule in
`docs/traefik-certs-notes.md`: from inside, a dead router can still look alive.

```
curl -sI http://auth.schcal.org/                          # must be 301/308 to https
echo | openssl s_client -connect auth.schcal.org:443 -servername auth.schcal.org 2>/dev/null \
  | openssl x509 -noout -issuer -dates -ext subjectAltName
ssh root@172.31.12.99 pct exec 106 -- ss -tlnp            # 80 and 443, and nothing else
ssh root@172.31.12.99 pct exec 106 -- journalctl -u traefik -n 50 --no-pager
```

`issuer` must name **Let's Encrypt**, not *Let's Encrypt (STAGING)* — a staging leaf works in browsers
that carry the ISRG test root and fails everywhere else.

**Unpublish in one command.** `scripts/fleet/40-deploy-edge.sh` with no flags deletes
`/etc/traefik/dynamic/routers.yml`; certificates stay in `acme.json` (harmless, and they stop renewing
once no router asks for them). Use it if the IdP must come off the internet in a hurry.

**Renewals need no action:** the ACME resolver renews at 30 days remaining and checks every 12h. The
Let's Encrypt expiry email is the canary that renewals stopped (a router without `certResolver`, port 80
not arriving, a hostname pointed at an old host). Answer the email.

**Back it up.** `acme.json` lives inside the container, so only a PVE backup of CT 106 carries it off this
host — and an edge rebuilt without one means re-issuing everything:

```
ssh root@172.31.12.99 vzdump 106 --storage <store> --mode snapshot
```

**Restore it** — push the file back, hand it to the service account, restart. Never `cat` or `curl` it:
those are private keys.

```
ssh root@172.31.12.99 'pct push 106 /var/tmp/acme.json /etc/traefik/acme.json && \
  pct exec 106 -- bash -c "chown traefik:traefik /etc/traefik/acme.json && chmod 600 /etc/traefik/acme.json && systemctl restart traefik"'
```

**Upgrade traefik deliberately.** `40-deploy-edge.sh` deploys config, never a version — the edge runs a
GitHub-release binary, not a distro package, so an upgrade is a decision taken while reading the
changelog (router and provider syntax has broken across majors before). Then bump the pin, so a rebuilt
edge gets the version you actually ran:

```
ssh root@172.31.12.99 pct exec 106 -- bash -s <<'CT'
v=3.9.0                                    # the version whose notes you have read
base=https://github.com/traefik/traefik/releases/download
want=$(curl -fsSL "$base/v$v/traefik_v${v}_checksums.txt" | awk -v f=traefik_v${v}_linux_amd64.tar.gz '$2==f{print $1}')
curl -fsSL "$base/v$v/traefik_v${v}_linux_amd64.tar.gz" -o /tmp/t.tgz
echo "$want  /tmp/t.tgz" | sha256sum -c
tar -xzf /tmp/t.tgz -C /tmp traefik && install -m 0755 /tmp/traefik /usr/local/bin/traefik && rm -f /tmp/traefik /tmp/t.tgz
systemctl restart traefik && traefik version | head -2
CT
# then edit TRAEFIK_VERSION in configs/pins.env, commit, and run 40-deploy-edge.sh once more
```

If the new version will not start, the previous config is at `/etc/traefik/traefik.yml.prev`; the old
binary has to be re-fetched, which is exactly why `TRAEFIK_VERSION` names a version you can always
download again.

**Patch monthly, in a window** — `pct exec 106 -- bash -c 'apt-get update && apt-get dist-upgrade -y'`,
then restart the service if the libraries under it moved. Same cadence decision as the LXCs
(the **Patch cadence** note in `AGENTS.md`), same trade accepted openly: two
listeners instead of twenty-two, and every certificate renews without you.

---

## 7. What the tooling refuses, and why

| Refusal | Where | Reason |
|---|---|---|
| Re-pushing a version tag ghcr already has | `ci_gate.py` | a published artifact must be auditable; changes land as a new `-pN` |
| Dropping `-pN` entirely, or a same-series `-pN` that does not move forward | `ci_gate.py` | it would mutate the tag a promote moved `stable` to; revert forward instead |
| A channel tag moving to a digest no published tag carries | `promote.sh` | channels only point at built, published bytes |
| A promote dispatch rebuilding | `containers.yml` | that re-publishes the merge's artifact under a new digest |
| Formatting a disk that already carries a filesystem | `mount.py` / deploy | that disk may hold a world |
| Deploying without `FLEET_DATA_DEV`, or onto a tree that holds data but is not mounted | `tasks/gameserver.py` | a world on `scsi0` dies with the next rebuild |
| `qm destroy` when migration is not proven | `20-create-nodes.sh` | attachment is not migration; an unreachable host counts as unproven |
| Detaching an `scsi1` that is backed by something else | `15-ensure-data-disks.sh` | it is not a rebuild step |
| `podman rm -f` on a running world | quadlet handover | SIGKILL mid-flush corrupts a world; stop `--time 60`, then remove |
| Migrating while the server is running | `25-migrate-data.sh` | a live copy is not a copy |
| Destroying VM 205, ever | `30-create-proxy.sh` | `velocity.toml` and the fleet's forwarding secret live on its own OS disk; losing them means rotating the secret and redeploying every proxied node |
| Rebooting when the server answered | `reboot-gate.py` | an answered node is a working node; silence decides |
| Deploying a node whose running container is a different **server type** | `tasks/gameserver.py` | a deploy never bounces a live server; the restart is the operator's, so the deploy says so and names the command |
| Deploying a proxy whose running container predates the unit it was just given | `tasks/proxy.py` | the topology is read once, at start, and a proxy restart drops every connected player |
| A `--memory` limit at or above its VM's RAM, or a JVM heap with under a GB of VM headroom | `tests/test_node_lists_agree.py` | the guest OOM killer is not a container limit |
| Proving images while a node hosts players | `prove-images.py` | the run stops that node's server; §5.13 |
| `VMID_PROVE` is a fleet VM, or is a VM it did not create | `45-prove-release.sh` | the script destroys `VMID_PROVE` on the way out; only a `description: fleet-prove` VM is its own; §5.5 |
| Creating the proof VM when pve3 has less than its RAM + 1 GB free | `45-prove-release.sh` | an 8 GB VM on a tight host OOM-kills the fleet, not the proof |
| A second `45-prove-release.sh` while one is running | `45-prove-release.sh` | every run destroys the VM, so the loser would report the winner's images as failures; §5.5 |
| A manifest entry whose `type` is not a game type in `nodes.py` | `prove-images.py` skips it; `tests/test_node_lists_agree.py` refuses it | the rig proves every server, and a server nobody proves is a fleet bug |
| A manifest entry whose `type` has no `containers/<type>/Dockerfile` | `ci_gate.py` | the build would fail on a path nothing can build from, in a runner log instead of here |
| Two servers of one base disagreeing about a plugin they both declare, or about their base version | `tests/test_node_lists_agree.py` | the type exists so they cannot drift; duplicated pins are only safe while something checks them |

---

## 8. Troubleshooting

| Symptom | First check | Likely cause |
|---|---|---|
| Container not running after a deploy | `systemctl --user status <node>.service`, `systemctl --user show -p ConditionPathIsMountPoint -p ConditionResult <node>.service` | the mount is not active; the container is gated on it |
| `mountpoint -q` says no, unit exists | `systemctl status var-srv-<node>-data.mount`, `findmnt /var/srv/<node>/data` | `FLEET_DATA_DEV` names a device this node does not have |
| Deploy says *holds data but is not mounted* | `scripts/fleet/25-migrate-data.sh --dry-run <node>` | the world is still on `scsi0` — expected until §5.8 runs |
| Plugins missing in-game | `cat /run/fleet-verify.status`, `uv run pyinfra ... tasks/verify.py` | the image is older than the manifest; check the channel tag the node follows |
| New image, old plugins | `podman inspect --format '{{.ImageName}} {{.ImageDigest}}' <node>` | the node follows `stable` and you only published `stable-next` — promote |
| Container invisible in Cockpit | privileged session, reload Cockpit | cockpit-podman only scans other users' stores when privileged |
| Node never reboots for an OS update | `systemctl list-timers fleet-reboot.timer`, `mc-ping.py <ip>` | gate: the server answered, or outside `REBOOT_ONCALENDAR` |
| `qm status` / ssh oddities | spike-notes | grep as `core` fails silently — use `sudo grep`; nested `ssh … 'pct exec'` quoting mangles |
| `rpm-ostree rebase` does nothing | `configs/pins.env` ref | an unchanged ref is a no-op; rebase by `@sha256:<digest>` |

---

## 9. Glossary

- **uCore** — Fedora CoreOS (OSTree) with the fleet's additions; the node OS. Immutable; `/etc`
  drop-ins written by a deploy survive a rebase.
- **pumpkin-os** — `recipes/fleet.yml`, built by os.yml: uCore + sssd/oddjob-mkhomedir/python3.
- **quadlet** — a `.container` unit podman's generator turns into systemd units. Transient:
  `[Install]` + `daemon-reload` + `start`, never `enable`.
- **channel tag** — `stable` (what every node runs) or `stable-next` (unreleased; proven on the proof
  VM, deployed by nothing). The only moving server tags.
- **`-pN`** — plugin revision suffix on a server version tag. Changing a plugin bumps it; a
  version tag never changes bytes.
- **proof VM** — `VMID_PROVE` (191, `10.10.10.98`), created and destroyed by `45-prove-release.sh`. It
  runs every unreleased server image once and then dies; no node runs an unreleased channel (OS included).
- **world disk** — `pool/mcdata/<node>`, a host-owned zvol attached as `scsi1`, mounted at
  `/srv/<node>/data`, bind-mounted to `/data` in the container.
- **declared set** — `/etc/fleet/expected-plugins.<image>.txt`, the jars this node's image is
  supposed to have loaded, written by the deploy from `containers/images.json`.
