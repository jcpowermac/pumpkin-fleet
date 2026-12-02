# Edge + opening the fleet: handoff

Date: 2026-11-30. State below was measured on pve3 in this session, not assumed.
Design: `docs/superpowers/specs/2026-11-30-edge-day-one-design.md` (includes the *Amendment at
implementation* — read it before the design's prose, it supersedes it in three places).
Plan: `docs/superpowers/plans/2026-11-30-edge-day-one.md`. Runbook: `docs/operations.md` §6.1.
Commits: `b59ec11` `1a9e1e4` `20b702b` `442fc3a`.

## Fleet state, 2026-12-02 (supersedes the 2026-11-30 numbers below where they disagree)

The node/server-type retable landed (`fd0b3c0`…`97e40ad`): one image per server, and the four game
nodes now exist and are deployed.

| | |
|---|---|
| Game nodes | `201 lobby` **Fabric** (cut over from Paper), `202 knighted` Paper, `203 survival` Fabric, `204 neoforge` NeoForge 26.2 — all `active`, all `fleet-verify` `ok`, all answering a status ping with 0 players |
| Release proof | the canary node is **gone** (202 runs `stable` like every other node): `scripts/fleet/45-prove-release.sh` creates a throwaway VM (`191`, `10.10.10.98`), boots every game image in it, and destroys it — nothing a player can reach runs an unreleased build, OS included |
| Images | `pumpkin-fleet/{lobby,knighted,survival,neoforge,velocity}`, all with `stable` seeded to the digest of their pinned version tag — checked digest-for-digest, operations.md §5.5. Proven on real hardware twice: once with the rig on a node (`--channel stable`), and once end-to-end by `45-prove-release.sh` → **4/4 answered, stopped clean, VM deleted, 4 minutes** |
| Node OS | every node boots `pumpkin-os:stable`; `202` was hand-rebased off `:latest` and rebooted (spike-notes §14) and came back on its own — quadlet units boot via `WantedBy=default.target` + linger, not `enable` |
| VMs | `202`/`203` created 2026-12-02 at 4 GB, `204` at **8 GB** (`MEM_MB_NEOFORGE`, because its container limit is 6 g). World zvols `pool/mcdata/{lobby,knighted,survival,neoforge}`, attached as `scsi1`, formatted blank on first deploy — **still 0 snapshots, 0 backup jobs** |
| Proxy | `velocity.toml` now lists `lobby knighted survival neoforge` (it had served `plugins`/`vanilla` since the rename until restarted — spike-notes §28). `online-mode=true`, `player-info-forwarding-mode="modern"`, and `lobby` has `online-mode=false` with the secret in `config/FabricProxy-Lite.toml` — the identity path is intact.
  **Every backend is now a proxied backend** (measured on all four, 2026-12-02 evening): `PROXY_NODES` names all four, `velocity.toml` lists all four, every node runs `online-mode=false`, and the proxy's secret is in the config each piece of software owns — `config/FabricProxy-Lite.toml` on `lobby`/`survival`, `config/paper-global.yml` under `proxies.velocity` (`enabled: true`) on `knighted`, `config/proxy-compatible-forge.toml` (`mode = "MODERN"`) on `neoforge`. `podman exec <node> printenv VELOCITY_SECRET` answers on all four. Until this evening three of them were **not** proxied despite `PROXY_NODES`, for a reason that will bite again — spike-notes §32: a quadlet `Environment=` change never reaches a running container, and the deploy's `systemctl --user start` is a no-op. What is still **not** proven is the human half: nobody has been routed through the proxy, and nothing has confirmed a backend refuses an un-forwarded direct login (open work rows 9–10) |
| lobby's old Paper world | set aside, not deleted: `/var/srv/lobby/data/world.paper-pre-fabric` (Fabric would not load it — spike-notes §27) |
| Re-verify | `uv run pyinfra inventory/hosts.py --limit game_nodes tasks/verify.py -y`, then `python3 scripts/mc-ping.py 10.10.10.5{4,5,6,7} 25565`, then `… 10.10.10.52 24587` |

Unchanged by any of this: nothing is reachable from the internet (no NAT for 25565/24587), and **no
world is backed up anywhere** — so the "open work" list below is still the list, with four zvols in
item 2 instead of one.

## What exists and is running

| | |
|---|---|
| LXC 106 `traefik` | unprivileged, `onboot: 1`, `features: nesting=0`, no `mp0:`, 1 vCPU / 1024 MB / 4 GB on `pool`, `10.10.10.10/24` via `vmbr1`, **no sshd** |
| traefik | **3.8.0** (`sha256 266f4b02…742bd6`) at `/usr/local/bin/traefik`, pinned by `TRAEFIK_VERSION` in `configs/pins.env`; unit runs as user `traefik` with `CAP_NET_BIND_SERVICE`, `ProtectSystem=strict`, `NoNewPrivileges` |
| Listeners | `*:80`, `*:443` only (postfix on `127.0.0.1:25`). No dashboard: `api`/`ping` absent from the static config, `:8080` closed |
| Routes | one: `auth.schcal.org` → `http://10.10.10.53:9000` (authentik), with `security` (HSTS/nosniff) and `auth-ratelimit` (10/s avg, 30 burst) middlewares |
| Certificates | production Let's Encrypt, HTTP-01. `auth.schcal.org` SAN-verified, expires 2027-03-01, renews automatically |
| State on the box | `/etc/traefik/{traefik.yml,traefik.yml.prev,dynamic/routers.yml,acme.json}`. `acme.json` 0600 `traefik:traefik`, 15 980 bytes = **the LE account key and every leaf** |
| ACME address | `CT 150:/root/acme-email` (0600), substituted at deploy. **Never in git** — `git grep letsencrypt@gmail` must stay empty |
| NAT | 80 and 443 → `10.10.10.10`: **proven from the internet** (LE validated, browser test). 24587/25565 → Velocity: **not forwarded** |
| Players | cannot connect: `98.250.15.60:24587` is closed. Lobby runs `online-mode=false` and `25565` is *not* exposed, which is the only reason that is safe |
| Worlds | `pool/mcdata/lobby` (40.6 G used) — **0 snapshots, 0 backup jobs** |

### Re-verify in 60 seconds

```bash
python3 -m pytest -q                                              # repo green
ssh root@172.31.12.99 pct exec 106 -- ss -tlnp                     # 80/443 only
ssh root@172.31.12.99 pct exec 106 -- journalctl -u traefik -n 30 --no-pager
echo | openssl s_client -connect auth.schcal.org:443 -servername auth.schcal.org 2>/dev/null \
  | openssl x509 -noout -issuer -dates -ext subjectAltName          # "Let's Encrypt", not (STAGING)
curl -sI -m 8 http://auth.schcal.org/ | head -1                    # 308
python3 scripts/mc-ping.py 98.250.15.60 25565                      # what players will hit
ssh root@172.31.12.99 'zfs list -t snapshot -H -o name | grep -c mcdata'   # worlds backed up? (0 today)
```

## Decisions and overrides taken this session

- **community-scripts' installer was abandoned.** Its confirmation reads `/dev/tty`, so over ssh it exits
  `User exited script` and creates nothing. `35-create-edge.sh` builds the container itself and installs a
  **pinned, sha256-verified** GitHub-release binary — two things the installer cannot do (it takes `latest`).
- **`validate` does not exist in traefik 3.8's CLI** (only `version`, `healthcheck`). `40-deploy-edge.sh`
  checks a config by starting it: the previous file is kept at `traefik.yml.prev` and restored if the unit
  is not `active` 2 s later. A config error under `Restart=always` would otherwise loop silently.
- **`openssh-server` is removed at build.** `pct exec` is the administration path.
- **`--with-routers` is now reversible.** Omitting the flag deletes `dynamic/routers.yml` (certs are kept).
  Before this, the flag could add exposure and not remove it. **Unpublish = `scripts/fleet/40-deploy-edge.sh`
  with no arguments.**
- **The MFA gate was overridden by the operator.** The design required TOTP + required MFA before publishing
  authentik's login page; `auth.schcal.org` went out **single-factor** by operator decision. Recorded in the
  spec's Status and in the plan (Task 5 stays open). The page is now serving a **1-year HSTS with
  `includeSubDomains; preload`** — if the cert ever breaks, browsers refuse the host with no bypass except
  `chrome://net-internals/#hsts`.
- **HTTP-01 cannot issue before a router exists.** Cert and exposure therefore arrive in the same second,
  which is why the gate was placed where it was. Prove the ACME path on a **throwaway published name**
  (`www.schcal.org`) with `--staging`, then delete the probe router and `acme.json` so production starts clean.
  That was done; it cost no production rate limit.

## Open work, in order

| # | What | Owner | Note |
|---|---|---|---|
| 1 | **NAT the game port**: external **25565** TCP+UDP → `10.10.10.52:24587`. Using 25565 outside means players type `mc.schcal.org` (Squarespace has no SRV records, so an external 24587 forces `mc.schcal.org:24587`). | operator | verify with `scripts/mc-ping.py 98.250.15.60 25565` |
| 2 | **Back up the worlds.** `zfs snapshot` on `pool/mcdata/*` + a copy **off this pool**. The trap: `vzdump 201` captures the disposable OS disk only — the worlds are a separate ZFS volume, so a PVE backup does **not** cover them. Same-pool snapshots survive `rm -rf`, not a dead disk. | assistant, once a destination is named | |
| 3 | **Whitelist — and it is not the proxy's job.** `white-list=true`, `whitelist.json` empty, `enforce-whitelist=false` (so OPs bypass). Add names or generate the file. **Proxy authentication does not exempt a player:** Velocity has no whitelist of any kind (`grep -c whitelist /data/velocity.toml` → `0`), so after the proxy verifies a Mojang profile the *backend* applies its own whitelist to the forwarded name — measured with a SoulFire offline account against the same Paper build as `knighted`: `Disconnecting capbot01: You are not whitelisted on this server!`, and the same client joins the instant `white-list=false` (spike-notes §35). Today a player routed to `lobby`, `knighted` or `survival` is kicked by that backend. Three of four nodes have it on: `lobby` because offline mode *writes* `white-list=true` at first boot (spike-notes §31), `knighted`/`survival` because they ran proxied before — set `white-list=false` explicitly if that is what you want, since `lobby` will keep regenerating it |
| 4 | **Cap `max-players`.** It is 20 as a config line, not a measurement; capacity work is parked in `docs/capacity-test-research.md`. | operator | |
| 5 | **MFA on the authentik admin** (plan Task 5): TOTP + require MFA, or unpublish. Then re-decide whether the page keeps its HSTS header set. | operator | protects the admin, not the players |
| 6 | **Block `/if/admin/` at the edge from outside.** authentik's admin console is served on the same public host as the login page. ~10 lines in `routers.yml`. Highest-value part of "hide what this is"; branding/CSS changes are cosmetic next to it. | assistant | |
| 7 | **Backup coverage for CT 106.** `acme.json` holds the LE account key; the container is in no backup job. Losing it means a fresh account + re-issuing every hostname under per-account rate limits. | operator | `vzdump 106 --storage <store> --mode snapshot` |
| 9 | ~~Deploy the other three as proxied backends~~ **done, 2026-12-02** (assistant, on the instruction that every game server must hold the forwarding secret and be configured for Velocity). Deployed one node at a time — `uv run pyinfra -y inventory/hosts.py --limit <node> tasks/gameserver.py`; the comma form silently matches nothing, spike-notes §33 — and all four now answer `online-mode=false` with the secret in the config their own software reads. Restated because it is the fleet's security shape: every backend is `online-mode=false`, so a *direct* `25565` connection is trusted only as far as the forwarding secret, which is acceptable while `25565` stays unexposed (row 1) and is exactly why row 10 must be measured rather than assumed. | assistant, done | closed the half-wired `[servers]` above |
| 10 | **Forwarding properties: (b) is measured, (a) still needs a real client.** (b) A direct `25565` connection with no forwarding signature is refused — measured on Fabric+FPL (`survival`) *and* Paper (`knighted`), both answering `This server requires you to connect with Velocity.` (spike-notes §35). (a) still missing: a player entering at the proxy and arriving with their real name and Mojang UUID. **SoulFire cannot do it** — its `--forwarding-bypass-*` throws `NullPointerException` at `ForwardingBypass.onPacketReceive:179` on the login query, so it can only reach a backend that does not require forwarding, and the proxy is `online-mode=true` regardless (spike-notes §37). Needs a real Java Edition account, or a bot-only target (capacity doc §11). | you, with a Microsoft account | the remaining half |
| 8 | Authentik **embedded-proxy outpost** with `authentik_host: https://auth.schcal.org` + a `fleet-forward-auth` provider. No route uses forwardAuth yet. UI work: the API token in CT 150 is **expired**. | operator + assistant | design step 5 |
| 11 | ~~`knighted`'s container limit is above its VM's memory~~ **fixed, 2026-12-02** (assistant, on the instruction to perf-test and size the machines). The guard in `tests/test_node_lists_agree.py` had been *tolerating* `Memory=4g` in a 3.8 GiB VM ("equality at the ceiling is the tolerated floor"), so it now requires a gigabyte of VM RAM above the container ceiling. New shapes, applied to the VMs with `qm set` after a clean shutdown and through the deploy: `lobby`/`survival` 4096→6144 MiB (container `5g`, heap `3G`), `knighted` 4096→8192 (`6g`/`4G`), `neoforge` 8192→10240 (`6g`/`4G`). Available RAM per node went from 0.55–0.64 GiB to 1.59–4.57 GiB; pve3 still has ~11 GiB free. Sizing reason is a 100-bot measurement, not a guess (capacity doc §12). | done | spike-notes §36, §38 |

| 12 | **Fabric and NeoForge are unsized by measurement.** The 100-bot run (capacity doc §12) was Paper only: `lobby`/`survival` (fabric, `5g`/`3G`) are inherited guesses and `neoforge` (`6g`/`4G`) is the likely heap-pressure point, since mods load into the heap. The recipe and the four walls around it are in spike-notes §38; a rerun is a quadlet unit on VM 191 plus a bigger account list. | optional | capacity doc §12 |

**Deliberately not done:** OPanel OIDC wiring (held — its HTTPS prerequisite is now met); forwardAuth on
any route; nodes 202–204; authentik's move to a VM (gated on a tested `pg_dump` and on
`docs/ldap-sssd-offline-investigation.md`); `inventory/hosts.py` (the edge is managed with `pct`, not
pyinfra, so there is no inventory host — add one when something deploys to it).

**Separate finding, still open:** `/srv/lobby/data/opanel/INITIAL_ACCESS_KEY.txt` is world-readable on the
lobby node; operations.md says to delete it after first use.

## Traps that cost time this session (symptom → cause)

| Symptom | Cause / fix |
|---|---|
| community-scripts prints `User exited script`, nothing created | confirmation reads `/dev/tty`; needs a PTY. Don't automate it — see decisions |
| `apt-get install traefik` → *Unable to locate package* | Debian 13 has no traefik package; it's a GitHub release binary |
| `pct push 106 /local/path …` → *failed to open … for reading* | `pct push` reads paths **on pve3**. `scp` to `/var/tmp` first, then remove the copy (it carries the ACME address) |
| `Failed to exec "traefik"` under `pct exec` | `pct exec`'s PATH lacks `/usr/local/bin`; use the absolute path |
| `command not found: validate` | traefik 3.8 has no `validate` subcommand |
| `Host(): no args for matcher Host` in the log | nested-quote mangle: `bash -c "…Host(\`x\`)…"` eats the backticks. Use `pct exec 106 -- bash -s <<'EOS'` (AGENTS.md says the same) |
| `find / -name server.properties` finds nothing on a game node | the world is a **separate mount** (`/var/srv/lobby/data` on `/dev/sdb`); `-xdev` (or the root search) won't cross into it |
| login page reachable, but nobody can join Minecraft | `white-list=true` with an empty `whitelist.json`, and no game-port forward. Both look like "the server is down" |
| `authentik` API returns HTML | needs `Accept: application/json` (AGENTS.md). `/api/v3/health/` is 404 on this authentik version — its own 404 page, not an edge problem |
| LAN test passes, service is actually broken | split DNS/hairpin: `98.250.15.60` answers from inside. Check the game port and every route from outside |

## Contact surface, if you only read one line

`auth.schcal.org` is a **single-factor** login page for the system that controls SSH to every game node,
published on the public internet with a valid certificate; the worlds have **no backups**; and players
cannot yet connect because the game port is not forwarded.
