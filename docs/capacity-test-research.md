# Capacity testing with simulated players — research, not yet a design

Status: **parked**. Research done 2026-11-30; nothing chosen, nothing built. Other work comes first.
To pick up: answer §7, then spike §8, then write the design in `docs/superpowers/specs/`.

## 1. Intent

Find out how many concurrent players a fleet node actually holds, by logging in a
ladder of players — Fibonacci stages, up to 34 — and reading performance metrics off
the server while they behave like players.

Not a design doc: the biggest fork in the road (§7) is unanswered, and it changes
which harness gets built.

## 2. Fleet state when researched (2026-11-30) — re-check all of this

| Fact | How it was checked |
|---|---|
| VMs 201–204 running, `cores: 4`, `memory: 4096` each | `ssh root@172.31.12.99 'qm config 203; qm list'` |
| pve3 host: 16 cores, Ryzen 7 5825U, 58 G | `nproc; free -g` on pve3 |
| **No game container is running on any node** — only `quay.io/cockpit/ws` | `sudo podman ps -a` on 10.10.10.54/.56 |
| 201 (`lobby`) still holds pumpkin leftovers: `pumpkin.toml`, `libopanel_pumpkin.so` | `ls /srv/lobby/data` |
| 203 (`vanilla`) has a Fabric world and `server.properties` | same |
| `online-mode=true`, `white-list=true`, `max-players=20`, `view-distance=10`, `simulation-distance=10`, `enable-rcon=false` | `grep -Ei "online\|white-list\|max-players\|rcon" /srv/vanilla/data/server.properties` |
| `/srv/<node>/data` is **not** on the `pool/mcdata/<node>` zvol yet — data-disk migration (§5.8 of operations.md) has not run | `findmnt \| grep mcdata` → empty |
| No `java` and no `node` inside the game VMs | `command -v java node` |
| PSI is available in-guest; cgroup v2 with `cpu.stat` is present | `cat /proc/pressure/cpu` on 10.10.10.56 |
| `pvesh get /nodes/pve3/qemu/203/rrddata` returned **nothing** — VM metrics are not flowing; investigate before relying on host-side RRDDATA | `pvesh get ... --output-format json` |

Laptop (where the load driver will run): Node v26.13.1, Python 3.11.8 (uv 0.8.17),
podman 5.8.1, **Java 21 only** — SoulFire wants Java 25.

The upside of "nothing is running": a capacity run is the first real workload on this
fleet, so nothing real is at risk, and nothing has to be torn down first.

## 3. Bots: the obvious tool does not work

| Tool | Speaks our version (Java **26.3**, protocol **777**)? | Auth | Notes |
|---|---|---|---|
| **mineflayer** | **No.** Supports up to 1.21.11; [issue #4213](https://github.com/PrismarineJS/mineflayer/issues/4213) open since 2026-11-14. Forcing an old client through ViaVersion reports "problem inflating chunk". | MS / offline | Rules out the obvious "write a mineflayer script" answer. |
| **SoulFire** ([soulfiremc.com](https://soulfiremc.com), AGPL-3.0, 627★) | **Yes — native 26.3 client.** `--bot-protocol-version "RELEASE\|777"` *is* 26.3. Also ships ViaFabricPlus for older/other targets. | MS / **offline** | Headless CLI, staged-load-test docs, HTTP/JSON + gRPC API, TypeScript and Python SDKs, Docker Compose. Best fit. Needs **Java 25**. |
| posse-mc ([G0Osey99/posse-mc](https://github.com/G0Osey99/posse-mc)) | **Unknown.** Says "1.8.9 → latest", but verified only through **26.1**, and it builds on `prismarine-registry`/minecraft-data, whose `protocolVersions.json` last gained a 26.3 *snapshot* entry. | MS / offline | Node 22+ (laptop has it). Mineflayer-compatible API, fleet-optimised: 30 bots ≈ 42 MB heap / 529 MB RSS, 6.6% CPU/core vs mineflayer's 20.1% — the right shape for a swarm. Good fallback if it joins 26.3. |
| BetterStressbots (Paper plugin, "1.21.x and 26.x") | Yes, but **server-side fake players** | n/a | Zero infra, no `online-mode` change. Skips auth/encryption/netty entirely, so it measures the tick loop only, not the network path. Cheapest possible probe; weakest "is this real" claim. |
| IgniteTestTool | 1.21.4–1.21.11 only | — | Out of version range. Its [methodology](https://ignitedstudios.dev/guides/load-test-minecraft-server-with-bots) is the best write-up found and is worth copying (see §6). |
| dodoflix/minecraft-stress-tester, PureGero/minecraft-stress-test, mc-gameplay-bench | unverified for 26.3 | offline mostly | Not chased; all predate or sidestep the 26.3 problem. |

**Conclusion so far:** SoulFire is the only tool found that is documented to speak
26.3 today, offline accounts included.

Headless shape (from [CLI mode](https://soulfiremc.com/docs/start-here/cli-mode)):

```sh
java $SF_JVM_FLAGS -jar SoulFireCLI.jar \
  --account-file accounts.txt --account-type OFFLINE \
  --bot-address 10.10.10.54:25565 --bot-protocol-version "RELEASE|777" \
  --bot-join-delay-min 1000 --bot-join-delay-max 3000 --start
```

`$SF_JVM_FLAGS` in the docs is `-Djava.awt.headless=true -Xmx2G -XX:+EnableDynamicAgentLoading`
plus ZGC/compact-headers tuning — the same flag family `containers/papermc/entrypoint.sh` uses.

## 4. Auth: bots cannot join the fleet as it is configured

All nodes are `online-mode=true` and whitelisted. 34 licensed accounts are not a thing
we will obtain, so the accepted shape is:

- Run against a **disposable copy** with `online-mode=false`, firewalled / LAN-only —
  an offline-mode server on a routable address lets anyone impersonate anyone.
- `white-list=false` (or seed it with the bot names), `max-players` ≥ 40, and
  `bukkit.yml settings.connection-throttle: -1` for the run — 34 joins from one IP is
  otherwise throttled (4000 ms default) and reads as an attack to any anti-bot layer.
- Put the bots in a LuckPerms group with normal-player permissions, so they walk the
  same code paths as people.
- Keep **one real account** in the run. A human joining alongside the bots is the
  cheapest proof the harness is measuring something real, and it is the only way to
  sanity-check the "real players" claim.

Also true and easy to forget: an offline-mode copy is a different server in one
respect — no Mojang session/key exchange — so it under-measures auth and encryption
cost. At 34 players that is a rounding error, not a reason to build account automation.

## 5. Metrics: mostly free, and no Prometheus needed

TPS alone is a liar at our scale — it sits at 20 until the tick budget is already
blown. **MSPT** (ms spent per tick, out of a 50 ms budget) is the number to chart,
with TPS as the confirmation that MSPT has passed 50.

| Signal | Source | Cost to get |
|---|---|---|
| TPS, **MSPT**, CPU, heap, disk | **spark** — `spark tps`, `spark health`, `spark profiler start/stop --save-to-file` | **nothing on Paper**: spark has been bundled since Paper 1.21 ([Paper#11093](https://github.com/PaperMC/Paper/pull/11093)), so `papermc` already has it. Needs the spark mod added to `fabric` / `neoforge` — a `containers/images.json` change through the sha-gated CI path. |
| Tick time on demand, scripted | **RCON**: `enable-rcon=true` + password, poll `/spark tps`, `/mspt`, `/gc` | one property flip on the copy. RCON is vanilla, so it works on Paper, Fabric and NeoForge alike. Caveat: RCON runs on the main thread, so sample at ≥5 s, never in a tight loop. |
| CPU pressure, throttling | in-guest `/proc/pressure/cpu` (PSI, **verified present**) and the container scope's `cpu.stat` (`nr_throttled`, `throttled_usec`) | read over ssh |
| Container vs VM headroom | `podman stats`, cgroup `memory.current` vs the `Memory=4G` quadlet limit | read over ssh |
| VM-level CPU/mem from outside | `pvesh get /nodes/pve3/qemu/<vmid>/rrddata` | currently **returns nothing** — fix or skip (§2) |
| Join success, RTT, actual connected count | driver-side; the repo already has `scripts/mc-ping.py` for a status ping | reuse |

What spark does **not** do: it has no Prometheus or CSV export
([lucko/spark#473](https://github.com/lucko/spark/issues/473) still open). Reports go
to the web viewer or a local `.sparkprofile`. So the sampled time series has to come
from RCON + host-side reads, and spark stays what it is good at — the "why" (a
profile, sorted by plugin, from the run that fell over).

Also found: Minecraft 26.x has a built-in **Server Management Protocol**
(`management-server-*` in `server.properties`, JSON-RPC over WebSocket, secret-authed).
It covers players, allowlist, ops, settings and game rules — **not** tick/perf metrics.
Not useful for this, noted so it doesn't get re-researched.

## 6. Method (mine; the Ignited guide argues the same)

- **Fibonacci ladder as cumulative connected players:** 1 → 2 → 3 → 5 → 8 → 13 → 21 → 34,
  each stage held for a fixed observation window (order of minutes), not instant joins.
- **A baseline with nobody online** first, so the delta is attributable.
- **Record actual connected count at every stage**, not the requested count. SoulFire's
  own load-test doc warns the requested number includes bots stuck reconnecting — that
  is how a run looks fine while measuring nothing.
- **A stop condition per stage** (MSPT over a limit, or disconnects), decided before the
  run, and stop ramping once the workload itself gets unreliable.
- **Idle bots lie.** A bot that joins and stands still costs an entity and some chunks.
  Real load is walk + chat + menus + commands. At minimum a "mixed" profile; one run of
  "N bots open the same menu" is what finds a plugin doing a DB read on the main thread.
- **Bots parked at spawn never explore.** Chunk generation stays untested unless the
  world is pre-generated or tested separately. Worth saying out loud in any report.
- **Off-host driver.** SoulFire on the laptop (or a container elsewhere), never on pve3:
  the load generator eating CPU from the same 16-core host pollutes the number being measured.
- **Report shape:** stage, connected count, MSPT p50/p95, TPS, PSI/throttle counters,
  heap floor, disconnect count, join time — plus a spark profile for the failing stage.
  A heap's *floor* rising is the leak signal; its peaks are just a sawtooth.
- Known limits of any bot test: one source IP, no rendering, no modded-client packets,
  LAN network. Different hardware ⇒ comparison, not capacity.

## 7. The open question (answer this first — it picks the harness)

Which server is the subject?

1. **Paper `lobby` only** — smallest useful thing; exercises the plugin set
   (LuckPerms + OPanel; the Via* suite sits on the proxy, not on a backend) and spark is already
   bundled. **My pick for the first run.**
2. **Each of the four nodes** — answers "what does each hold", but needs spark in the
   `fabric`/`neoforge` images (manifest change, CI gate, new `-pN`). Translation is on the proxy
   (2026-12-02), so a bot reaching a node **directly** must speak that node's native protocol;
   through the proxy it may speak anything Via* translates.
3. **Paper, `stable` vs `stable-next`** — a regression gate: same ladder, same world
   copy, same seed, diff the MSPT curves. Biggest harness (repeatability, world pinning,
   a verdict, a CI shape), and the most valuable over time.

## 8. My standing calls, until overridden

- Target a **disposable copy** (fresh world, or `zfs clone` of a `pool/mcdata/<node>`
  snapshot into a scratch VM), never a live node. Cheap thanks to the host-owned data
  zvol — note that migration has not run yet (§2), so on the current nodes the world is
  still on the disposable OS disk.
- **SoulFire + offline accounts**, Java 25 on the laptop, driver off-host.
- Metrics = **RCON sampling + in-guest PSI/cgroup + spark for the "why"**. No Prometheus
  or Grafana for a 34-player probe; a CSV and a chart in the report folder is enough.
- Fibonacci means **cumulative 1,2,3,5,8,13,21,34** with held stages. If it meant "join
  one bot every 1,1,2,3,5,8,13,21 s", the harness barely changes — the ramp script does.

## 9. First spike, when picked up (throwaway, ~an hour)

1. Bring up one Paper node (the existing `tasks/gameserver.py` path) with a fresh world,
   `online-mode=false`, `white-list=false`, `max-players=40`, RCON on, throttle off —
   firewalled.
2. Install Java 25 on the laptop, download `SoulFireCLI.jar`, write 3 fake accounts,
   `--bot-protocol-version "RELEASE|777"`, `--start`.
   **This is the go/no-go**: does a bot actually join and *stay* joined on 26.3?
3. Confirm `spark tps` answers over RCON and that a host-side PSI/cgroup read works
   against the node while the bots sit there.
4. If (2) fails, re-test posse-mc against the same server; if that fails too, the
   honest fallback is BetterStressbots with its limits stated in the report.

Only after that spike: write the design, then the plan.

## 11. The §9 spike, run 2026-12-02: SoulFire joins 26.3, one bot at a time

**Step 2 was the go/no-go, and it is a GO.** A SoulFire bot with an offline account joined the
fleet's **exact pinned Paper build** (`paper-26.3-258.jar`, sha `c5df5fb9…` = `PAPER_SHA256`) and
stayed in until the harness was killed:

```
[16:41:03 INFO]: System chat: solo joined the game      # server
[..] solo joined the game                                 # SoulFire, then ~100 s of uptime
```

Harness (all of it throwaway, under `~/sfspike`, nothing on the fleet touched):

- Java 25 without sudo: the Adoptium tarball
  (`api.adoptium.net/v3/binary/latest/25/ga/mac/aarch64/jdk/hotspot/normal/eclipse`) unpacked to
  `jdk25/Home/bin/java`. `brew --cask temurin@25` needs a password, so the tarball is the way here.
- `SoulFireCLI-2.10.10.jar` (679 MB) from **`soulfiremc-com/SoulFire`** releases; the
  `SoulFireClient` repo only has GUI installers. First launch downloads a ~750 MB runtime into
  `~/.soulfire` (cached afterwards, and it auto-detects `macos-arm64` / Minecraft 26.3).
- **`-Xmx2g` is not optional.** At the default heap the run dies in Fabric mod discovery as a
  misleading `Mod discovery failed!`, which is really
  `OutOfMemoryError` in classgraph while it scans `managed-mod-2.10.10.jar`'s nested
  ViaFabricPlus jars.
- **Do not run it in podman.** SoulFire is the real Minecraft client (LWJGL, Vulkan on llvmpipe,
  SDL `dummy` window). It reached `Setting user: SoulFire` inside the laptop's **2 GiB** podman
  machine and the kernel OOM-killed the container (exit 137). On the host it is fine.
- Server side: `eclipse-temurin:25-jre-noble` (arm64-native — the fleet's images are amd64 and an
  emulated boot buys nothing for a client test), the pinned jar mounted read-only,
  `-XX:+UseZGC -XX:+UseCompactObjectHeaders`, port published to the host.
- The join itself, which is the whole command worth remembering:

  ```
  jdk25/Home/bin/java -Xmx2g -XX:+UseZGC -Dsf.flags.v2=true -jar SoulFireCLI.jar \
    --account-file=one.txt --account-type=OFFLINE --bot-address=127.0.0.1:25565 -s
  ```

  `--account-type OFFLINE` = one username per line, and per upstream it only works on servers that
  accept offline accounts (§4 still holds: nothing about this reaches the real proxy, which is
  `online-mode=true`). `-s` starts the session; `--bot-protocol-version` was unnecessary because
  the bundled client *is* 26.3/777.

**Then it stopped at 10 — and the wall was connect *rate*, not bot count.** SoulFire had in fact
built and started all ten bots (`instance_audit_logs` → `BOT_DESIRED_STATE_CHANGE {"count":10,
"botIds":[…10…]}`), so accounts were never the limit; the first attempts all came back
`Connection throttled! Please wait before reconnecting.` at SoulFire's defaults
(`--bot-concurrent-connects=1`, `--bot-join-delay-min/max` = 1000/3000 ms).

Widening the stagger is what fixed it. All ten are in, ~8 s apart, with **no** throttle messages:

```
java -Xmx2g -XX:+UseZGC -Dsf.flags.v2=true -jar SoulFireCLI.jar \
  --account-file=accounts.txt --account-type=OFFLINE --bot-address=127.0.0.1:25565 \
  --bot-concurrent-connects=1 --bot-join-delay-min=7000 --bot-join-delay-max=9000 -s
# server: 10 × "System chat: fleetbotNN joined the game"
```

**Correction to what this doc said first:** I read "the server logged zero throttle lines" as
evidence the client was throttling itself. Wrong — with the wider stagger the server accepts
everything and the message simply never appears, so it is a per-source-address **connection rate
limit below the application** (server or `gvproxy`), silent in the server log. Its owner is still
unidentified, and there is nothing to tune on the server side either: Paper 26.3 keeps the
`messages.kick.connection-throttle` *string* with no setting behind it. What matters is the rule —
**from one source address, connect at most one bot per ~8 s**; SoulFire's default 1–3 s spacing
buys nothing but throttle messages. For §6's staged ramp that is fine (34 bots ≈ 4–5 minutes of
joining), and a faster ramp means source diversity via SoulFire's `--proxy-file` rather than
tighter loops.

Still the right lever for a scripted harness: every run starts an Armeria server — `RPC Server
started, listening on <random port>` — with `soulfire.v1.InstanceService` and `BotService` over
gRPC **and** JSON (`/v1/instances/{id}/bots`, `…/bots/{id}/pov:watch`), which is exactly the
drive-and-observe surface §6's method wants; it answers `UNAUTHENTICATED: Authorization token is
missing`, state lives in `~/.soulfire/soulfire.sqlite` (`instances`, `instance_desired_bots`,
`instance_audit_logs`) and tokens are JWTs signed by `~/.soulfire/secret-key.bin`.

Two §9 steps were still unproven then — RCON metrics and a host-side PSI read under load. Both are
now done, in §12, and they answered the sizing question.
## 12. Run 2026-12-02 (b): 100 bots on a real node — CPU, memory and what actually limits a server

§11 proved one bot joins; this is the perf run the ladder was for. **The fleet's memory sizing changed
because of it** (`configs/pins.env`, `scripts/fleet/nodes.py`): the nodes were RAM-starved, not
CPU-starved, and one container limit was even *above* its VM's RAM (spike-notes §36).

§11's blocker still applies — bots cannot reach a backend that requires forwarding — so the target is
a node that does not require it. §11's other finding (metrics) is what made this cheap: Paper's own
`/mspt` over RCON is the tick metric, no spark needed.

| Thing | Value |
|---|---|
| Machine | throwaway VM 191 (`MEM_MB_PROVE`), **4 vCPU, 8192 MiB**, FCOS, on pve3 (Ryzen 7 5825U) |
| Server | the fleet's `knighted:stable` (Paper 26.3-258), `-Xms4G -Xmx4G` G1, container `--memory 6g`, LuckPerms + OPanel, `view-distance=10`, `simulation-distance=8` |
| Entrypoint | **bypassed** (`Entrypoint=/bin/sh`, script mounted at `/scripts/start.sh`): the fleet entrypoint deliberately keeps `online-mode=true` when there is no forwarding secret, so a bot target has to opt out explicitly and must never be mistaken for a fleet node |
| Run as | a quadlet unit (`perf-k.container`) with `Restart=on-failure` — `podman run -d` from ssh dies with the session (spike-notes §16) |
| Bots | SoulFire 2.10.10 on Java 25, `--account-type=OFFLINE`, 99 accounts, `--bot-concurrent-connects=1 --bot-join-delay-min=5000 --bot-join-delay-max=8000` (≈ one join per 6.5 s, the §11 rate wall), client heap `-Xmx7g` — **≈150 MB of client RAM per bot**: 40 bots at `-Xmx1g` died with `OutOfMemoryError: Java heap space` at player 5 |
| Metrics | RCON `/mspt` (avg/max of a 50 ms budget) + `/list`, container `cpu.stat` `usage_usec` deltas, `memory.current`, `cpu.pressure`, `/proc/pressure/cpu`, `-Xlog:gc*:file=/data/gc.log` |

Measured, 46 minutes, one `Can't keep up` count kept at zero the whole time:

| Load | tick avg (ms / 50) | worst tick | cores used | container memory |
|---|---|---|---|---|
| idle, 0 players | 0.1 | 1.6 ms | 0.03 | 3.5 GiB |
| 40 bots idle | ~5 | 53 ms | 0.21 | 4.0 GiB |
| 99 bots idle | 10.5 (21%) | 66 ms | 0.37 | 4.25 GiB |
| 99 bots, mass-teleport storm (4 waves × 450 blocks) | 13–15.5 (31%) | **502 ms** | ≤ 0.9 | 4.3 GiB |
| 99 bots, CPU capped to **1 core** | 10.1 | 66 ms | 0.37 | 4.25 GiB |
| 40 bots, CPU capped to **0.5 core** | 4.5 | 18 ms | 0.18 | 3.9 GiB |

1. **Do not add cores.** 100 players on one vCPU measured the same as on four (10.1 vs 10.5 ms avg),
   and the container used 0.37 cores. Minecraft's tick loop is single-threaded, so more vCPUs cannot
   raise the ceiling — a faster single core would. Four vCPU is already slack for a fleet node; the
   other three soak up chunk gen, plugins and async workers, not the tick.
2. **RAM was the real constraint, and it was undersupplied.** JVM `VmRSS` 4.36 GiB at 100 players with
   a 4G heap, i.e. ~0.36 GiB of heap-external (metaspace, thread stacks, native, chunk pools). So a 4G
   heap wants a 6g container inside an 8 GiB VM, which is now `knighted`'s shape; the previous 4 GiB VM
   with a `Memory=4g` limit had nothing enforcing anything.
3. **GC is not the problem at this size**: 96 young pauses over 46 minutes, worst stop-the-world
   **140 ms**, only two above 100 ms. (Reading raw `ms` values off `gc.log` lies: the largest number in
   the file was 1404 ms and belongs to a *concurrent* phase — grep the `Pause` lines only.)
4. **What does hurt is chunk work on the main thread.** Dragging 99 players into ungenerated terrain
   cost a 502 ms tick (~10 ticks gone) and lifted the average to 15.5 ms — while TPS stayed at 20. If a
   node ever drops ticks it will be this, not CPU or heap. The levers are `simulation-distance` (8),
   Paper's chunk-loading settings, and the disk under `pool/mcdata`.
5. **Joins hitch.** One bot joining cost a 259 ms worst tick; 40 staggered joins cost 53 ms. A party
   arriving at once is a visible stutter, and a staggered arrival is free.

What this does **not** cover, and would change the numbers: bots stand still (no mining, mob farms,
redstone, or plugin work beyond LuckPerms + OPanel); all 99 come from one source address; offline mode
so no Mojang auth path; `lobby`/`survival` (Fabric) and `neoforge` (modded, the likely heap pressure
point) are unmeasured; and nothing went through Velocity, because SoulFire's forwarding bypass is still
broken (spike-notes §37).

To repeat it: `scripts/fleet/45-prove-release.sh --keep` for the VM, then a `perf-k.container` quadlet
like the one above (`Memory=6g`, `-Xms/-Xmx4G`, RCON on), `sudo loginctl enable-linger core` on the
prove VM (it lacks the deploy's linger step, so containers die with the ssh session), open `25565` and
`25575` in firewalld (the prove script's ping runs *inside* the guest, so nothing ever needed them),
and drive it with `--account-file` lists. Read `--help` before trusting a SoulFire flag: half the ones
I have "found rejected" never existed (spike-notes §37).

## 10. Re-verify before trusting this doc

The version-support rows (§3) are the parts most likely to rot — mineflayer 26.3 may
land any day, and SoulFire's support moves with releases. Re-check
`qm config <vmid>`, `server.properties`, running containers and the data-zvol
migration before acting on §2.
