# Velocity Integration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Put the fleet's game servers behind Velocity with modern player-info forwarding, a shared forwarding secret, and proxy-only access to backend ports, all driven from `configs/pins.env`.

**Architecture:** The proxy runs as a rootless quadlet container on a new uCore VM 205 (`tasks/proxy.py`). Config is not templated from the repo: each image carries the config its own server version generates (`default-velocity.toml` is extracted from the jar at build time), and a POSIX-sh converge lib inside the entrypoints rewrites only the keys the fleet owns, from `Environment=` lines the deploy renders. One pin (`PROXY_NODES`) decides which nodes are behind the proxy; a proxied node gets the forwarding secret, and its server then refuses any login that was not signed by the proxy. **Firewall and NAT rules are out of scope** — the operator handles network restriction; what this plan builds is the login-level protection that works without them.

**Tech Stack:** Python 3 (pyinfra 3, pytest), POSIX sh (container entrypoints), quadlet/systemd, Proxmox `qm` over ssh, GitHub Actions (`.github/workflows/containers.yml`), Modrinth (`scripts/resolve_plugins.py`).

**Spec:** `docs/superpowers/specs/2026-11-30-velocity-integration-design.md` — read it first; the doc links in its "Docs this rests on" section are the authority on every key name below.

## Global Constraints

- Velocity 4 requires Java 25; the image is `ghcr.io/jcpowermac/pumpkin-fleet/velocity`, pinned in `containers/images.json` at `4.3.1-45`.
- Node units stay **user** units (rootless podman as `core`); a quadlet unit is never `systemctl enable`d — boot persistence comes from its `[Install]` section.
- Proxy listen port is **24587** (`IP_VELOCITY=10.10.10.52`, already the Omada forward target). Backends keep **25565**.
- `forwarding.secret` is never committed, never printed by a command, never stored in `configs/pins.env`.
- Proxy heap is at most half the container memory limit (Velocity tuning doc): `Memory=2g`, `JAVA_MEMORY=1G`.
- `velocity.toml` keeps `online-mode = true`; backends set `server.properties online-mode=false`; Paper's `proxies.velocity.online-mode` mirrors **velocity's** value (`true`), per the forwarding doc.
- Legacy LXCs 100–107 stay untouched, and `10.10.10.52` is never given to LXC 101.
- Every version that enters `containers/images.json` arrives through `scripts/resolve_plugins.py` with its sha256; `scripts/ci_gate.py` then requires a new `-pN` revision for the touched image.
- The pinned proxy (`4.3.1-45`) ships **`player-info-forwarding-mode = "NONE"`** as its default; `"modern"` is never implied, only written.
- The `neoforge` image's loader series and Proxy Compatible Forge's supported MC move **together** (`26.2.0.95` + PCF 1.3.1, MC 26.2). Bumping `NEOFORGE_VERSION` past PCF's ceiling dies at mod construction; `tests/test_manifest.py::test_plugins_declare_mc_for_their_image` is what catches it.
- **Nothing in this plan touches `nftables`, `iptables`, or NAT.** Network-level restriction of `25565` is the operator's.
- Tests run with `uv run pytest -q` (pytest) and `bash tests/<name>.sh` (shell libs).

## Review Focus

- **A proxied node whose secret could not be read** → the deploy must fail, not start a server with `online-mode=false` and nothing in front of it. (Task 7)
- **A stale secret after the proxy's disk or VM is replaced** → backends kick every player with invalid forwarded data; the deploy must report proxy-side secret vs. backend-side secret as two named values. (Task 9, Task 10)
- **A node removed from `PROXY_NODES`** → it keeps `online-mode=false` and the old secret (the converger no-ops without a secret, on purpose, so an unlisted node's config is never rewritten), so joining it directly will fail until the operator sets `online-mode=true` by hand. The rollback runbook must say so out loud. (Task 4, Task 12)
- **A player connecting straight to a backend's `25565`** (there is no firewall in this plan) → the login must fail rather than succeed as an impostor; that is exactly what `proxies.velocity.secret` / `forwarding.secret` buys, so a proxied node whose config never converged is a security hole, not a cosmetic miss. (Task 4, Task 7, Task 10)
- **A future `NEOFORGE_VERSION` bump past PCF's supported MC** → the node dies at mod construction with `NoSuchFieldError: ModConfig$Type COMMON` (removed in NeoForge 26.3; upstream PR #94 unmerged), after a green deploy and a fresh image. The loader pin, the PCF entry's `mc`, and the image version move in one commit, and `test_plugins_declare_mc_for_their_image` is the guard. (Task 5)
- **`velocity.toml` normalised by Velocity on shutdown** (it rewrites its own config; comments move) → the deploy's drift check compares the keys the fleet owns, never the file's bytes or comments. (Task 3)
- **`try` naming a server that is down, or a `[servers]` entry that answers nothing** → the proxy starts and refuses players with a message that names no backend; the verify step must ping the proxy *and* each named backend and report which one refused. (Task 6, Task 10)
- **A brand-new volume** has no `server.properties`/`config/*` until the server's own first save, so a front-door converge can miss it once → the verify step must catch a proxied node still reporting `online-mode=true`. (Task 4, Task 10)

---

### Task 1: `render_quadlet` can put `Environment=` lines in a unit

**Files:**
- Modify: `scripts/render_quadlet.py` (`render_container_unit` only)
- Test: `tests/test_render_quadlet.py`

**Interfaces:**
- Consumes: nothing new.
- Produces:
  - `render_container_unit(node: str, image: str, channel: str, memory: str, java_memory: str, data_dir: str, env: list[tuple[str, str]] | None = None) -> str` — same output as today when `env` is `None`; each pair emits one `Environment=KEY=VALUE` line in `[Container]`, in the order given.


- [x] **Step 1: Write the failing tests**

In `tests/test_render_quadlet.py`, add two tests:

```python
def test_container_unit_emits_env_lines_in_order(): ...
    # render_container_unit(..., env=[("VELOCITY_SECRET", "abc"), ("PROXY_ONLINE_MODE", "true")])
    # asserts "Environment=VELOCITY_SECRET=abc" comes before "Environment=PROXY_ONLINE_MODE=true",
    # both inside [Container], and that a value containing = survives verbatim
    # (a secret is hex, but PROXY_SERVERS carries name=ip:port pairs)
def test_container_unit_without_env_is_unchanged(): ...
    # asserts the current byte-exact output for no env argument (guards every existing node)
```

- [x] **Step 2: Run them to confirm they fail**

Run: `uv run pytest tests/test_render_quadlet.py -q`
Expected: 2 FAIL (`TypeError` on the unexpected `env` keyword).

- [x] **Step 3: Implement**

One optional `env` parameter on `render_container_unit`, emitting `Environment=KEY=VALUE` lines in `[Container]` after `Environment=JAVA_MEMORY=…`. In the docstring, one line on why fleet knowledge arrives this way: the image is authoritative for what runs, the unit is the desired state, and the entrypoint converges `/data` from both (the `plugin-seed.sh` contract).

- [x] **Step 4: Run the tests**

Run: `uv run pytest tests/test_render_quadlet.py -q` → all PASS.

- [x] **Step 5: Commit**

```bash
git add scripts/render_quadlet.py tests/test_render_quadlet.py
git commit -m "feat(fleet): render Environment= lines into the quadlet unit"
```

---

### Task 2: `scripts/fleet/proxy.py` — the fleet's proxy knowledge, derived from pins

**Files:**
- Create: `scripts/fleet/proxy.py`
- Modify: `configs/pins.env` (new pins, below)
- Test: `tests/test_proxy_helpers.py`

**Interfaces:**
- Consumes: `render_quadlet.pin(key)` from `scripts/render_quadlet.py`.
- Produces (used by `tasks/proxy.py` and `tasks/gameserver.py`):
  - `PROXY_NAME = "velocity"`, `PROXY_DATA_DIR = "/srv/velocity/data"`, `PROXY_SECRET_FILE = PROXY_DATA_DIR + "/forwarding.secret"`
  - `proxy_bind() -> str` → `"0.10.10.0"`-style `"<addr>:<port>"`, from the new `PROXY_BIND` and `PROXY_PORT` pins.
  - `proxy_servers() -> list[tuple[str, str]]` → `[("lobby", "10.10.10.54:25565"), ("plugins", "10.10.10.55:25565"), ("vanilla", "10.10.10.56:25565"), ("neoforge", "10.10.10.57:25565")]`, from `IP_LOBBY`/`IP_PLUGINS`/`IP_VANILLA`/`IP_NEOFORGE` plus `BACKEND_PORT`.
  - `proxy_try() -> str` → `pin("PROXY_TRY")`, refused when its name is not in `proxy_servers()`.
  - `proxy_nodes() -> list[str]` → `pin("PROXY_NODES").split()`, `[]` allowed.
  - `proxy_online_mode() -> str` → `pin("PROXY_ONLINE_MODE")`, the single value that reaches both `velocity.toml`'s `online-mode` and each backend's `proxies.velocity.online-mode`.
  - `ensure_secret_cmd() -> str` → one shell line that creates the secret when absent and prints nothing: `[ -f <file> ] || { umask 077; openssl rand -hex 16 > <file>; }; chmod 600 <file>`.
  - `fetch_secret(ip: str, run=subprocess.run) -> str` → ssh `cat` of the secret through `run`; `SystemExit` naming `IP_VELOCITY` and the fix when the read fails or the value is empty. `run` is a parameter so the test needs no ssh.

- [x] **Step 1: Add the pins**

Append to `configs/pins.env`, in the same commented style as the neighbours:

```sh
# --- Velocity proxy (VM 205) ---
PROXY_BIND=0.0.0.0
PROXY_PORT=24587          # the Omada edge forward already points at 10.10.10.52:24587
BACKEND_PORT=25565        # what the proxy connects to on each game node
PROXY_TRY=lobby           # first server a player lands on; must name a [servers] entry
# Velocity authenticates players with Mojang; the backends must mirror THIS value in
# proxies.velocity.online-mode while their own server.properties is false (forwarding doc).
PROXY_ONLINE_MODE=true
# Nodes that sit behind the proxy: online-mode=false, forwarding configured, and the deploy
# refuses if the proxy's secret cannot be read. Empty means no node is proxied and a deploy
# changes nothing about them — the operator adds names here as they deploy each node.
PROXY_NODES=
```

- [x] **Step 2: Write the failing tests**

`tests/test_proxy_helpers.py`, five tests over the pure helpers (`proxy_bind`, `proxy_servers`, `proxy_try`, `proxy_nodes`, `proxy_online_mode`) plus two for the secret: `ensure_secret_cmd()` contains `umask 077`, the secret path, and no value; `fetch_secret` raises `SystemExit` when the injected `run` returns a non-zero exit and again when it returns an empty string, and returns the stripped value on success.

- [x] **Step 3: Run to confirm they fail**

Run: `uv run pytest tests/test_proxy_helpers.py -q` → collection error (`No module named 'proxy'`).

- [x] **Step 4: Implement `scripts/fleet/proxy.py`**

One line of approach: the module imports `pin` the way `tasks/gameserver.py` imports `render_quadlet` (path insert), and every helper is a pure read of pins except `fetch_secret`.

- [x] **Step 5: Run the tests**

Run: `uv run pytest tests/test_proxy_helpers.py -q` → PASS.

- [x] **Step 6: Commit**

```bash
git add configs/pins.env scripts/fleet/proxy.py tests/test_proxy_helpers.py
git commit -m "feat(fleet): pins and helpers for the Velocity proxy topology"
```

---

### Task 3: The proxy image carries its own default config and converges the keys the fleet owns

**Files:**
- Create: `containers/lib/proxy-config.sh`
- Modify: `containers/velocity/Dockerfile`, `containers/velocity/entrypoint.sh`
- Test: `tests/test_proxy_config.sh`
- Create: `tests/fixtures/default-velocity.toml` (the real file, extracted once)

**Interfaces:**
- Consumes: env set by the quadlet unit (Task 1's `env=` argument): `PROXY_BIND`, `PROXY_SERVERS` (`lobby=10.10.10.54:25565,plugins=…`), `PROXY_TRY`, `PROXY_ONLINE_MODE`, `PROXY_FORWARDING_MODE`.
- Produces: `seed_velocity_config <default_file> <target_file>` and `converge_velocity_toml <toml_file>`, POSIX sh, sourced the way `plugin-seed.sh` is.

- [x] **Step 1: Capture the fixture**

Extract the default config from the exact proxy jar the image pins, and commit it as the test fixture (this is what `config-version` correctness looks like offline):

```bash
mkdir -p /tmp/vel && cd /tmp/vel
curl -fsSLO https://fill-data.papermc.io/v1/objects/0844bcabdcdb4f5b875906fd4c3365bc1bb76918e42bc595ed88ad195258dd75/velocity-4.3.1-45.jar
REPO=~/Development/pumpkin-fleet
python3 -c "import zipfile;print(zipfile.ZipFile('velocity-4.3.1-45.jar').read('default-velocity.toml').decode())" \
  > "$REPO/tests/fixtures/default-velocity.toml"
```

**Already verified 2026-11-30:** the resource is exactly `default-velocity.toml` inside `velocity-4.3.1-45.jar`, and it carries `config-version = "2.9"`, `bind = "0.0.0.0:25565"`, `online-mode = true` and **`player-info-forwarding-mode = "NONE"`**. Copy the fixture to `containers/velocity/default-velocity.toml` only if a future bump's jar stops carrying it, and then add a `shortcut:` comment naming the upgrade (re-extract per bump).

- [x] **Step 2: Write the failing shell test**

`tests/test_proxy_config.sh`, in the voice of `tests/test_plugin_seed.sh`. Source the lib, work in `mktemp -d`, and cover: seed copies the fixture when the target is absent and leaves an existing target alone; converge sets `bind = "0.0.0.0:24587"`, replaces the whole `[servers]` body so the sample `factions`/`minigames` entries are gone and `lobby = "10.10.10.54:25565"` is present, rewrites `try = ["lobby"]`, flips `player-info-forwarding-mode` **from the shipped `"NONE"` to `"modern"`** (assert the fixture really starts at `"NONE"`, so the test proves the change rather than the absence of one), sets `online-mode = true`, and leaves `config-version = "2.9"` untouched; a second converge on the same file is byte-identical (idempotence is the whole reason this is a converge and not a render).

- [x] **Step 3: Run it to confirm it fails**

Run: `bash tests/test_proxy_config.sh` → `FAIL: … is not readable`.

- [x] **Step 4: Implement `containers/lib/proxy-config.sh`, then wire the image**

Both functions are line-oriented with a section flag (`awk` to the temp file, `mv` over the target): the `[servers]` section is rewritten between its header and the next line matching `^\[`, everything else is matched key-by-key. Follow `plugin-seed.sh`'s rules exactly — every condition an `if`, never an `&&`-list, POSIX sh only, and a header comment naming the binaries used and the base image that must provide them (`awk` is in `eclipse-temurin:25-jre-ubi10-minimal`: verify with `podman run --rm <image> command -v awk` and say so in the comment).

`containers/velocity/Dockerfile`: extract the resource from the verified jar in a build step (`COPY --from` a small `fedora` stage running `python3 -m zipfile`, or `python3` in an intermediate layer) to `/opt/default-velocity.toml`, and **fail the build when the resource is missing** — a proxy that silently ships no default config is a container that generates a config it cannot be converged from. Also `COPY containers/lib/proxy-config.sh /opt/lib/proxy-config.sh` with `--chown=1000:1000`, and fix `SERVER_PORT`/`EXPOSE` to stay `24587` (now true).

`containers/velocity/entrypoint.sh`: source the lib, `seed_velocity_config /opt/default-velocity.toml /data/velocity.toml`, `converge_velocity_toml /data/velocity.toml`, then the existing `exec java …`.

- [x] **Step 5: Run the test and build the image locally**

```bash
bash tests/test_proxy_config.sh
podman build -f containers/velocity/Dockerfile --build-arg VELOCITY_VERSION=4.3.1-45 \
  --build-arg VELOCITY_SHA256=0844bcabdcdb4f5b875906fd4c3365bc1bb76918e42bc595ed88ad195258dd75 -t velocity-tmp .
podman run --rm --entrypoint sh velocity-tmp -c 'test -s /opt/default-velocity.toml && command -v awk'
```
Expected: the shell test prints nothing and exits 0; the build succeeds; the last command exits 0.

- [x] **Step 6: Commit**

```bash
git add containers/lib/proxy-config.sh containers/velocity/ tests/test_proxy_config.sh tests/fixtures/default-velocity.toml
git commit -m "feat(velocity): ship the proxy's own default config and converge the fleet's keys"
```

---

### Task 4: Backend images converge their front door

**Files:**
- Modify: `containers/lib/proxy-config.sh` (new function), `containers/papermc/entrypoint.sh`, `containers/fabric/entrypoint.sh`, `containers/neoforge/entrypoint.sh`
- Test: extend `tests/test_proxy_config.sh`

**Interfaces:**
- Consumes: `VELOCITY_SECRET` and `PROXY_ONLINE_MODE` env (Task 7 puts them in the unit).
- Produces: `converge_backend_frontdoor <data_dir>` — edits `<data_dir>/server.properties`, `<data_dir>/spigot.yml`, and whichever of `<data_dir>/config/paper-global.yml`, `<data_dir>/config/FabricProxy-Lite.toml`, `<data_dir>/config/proxy-compatible-forge.toml` exist; a no-op when `VELOCITY_SECRET` is unset or empty. Wiring the **neoforge** entrypoint belongs here rather than beside the mod bump because it is the same three lines in all three images, and it stays inert until a secret reaches the unit (Task 5 lands the pin, Task 11 proves it).

- [x] **Step 1: Write the failing test cases**

Append to `tests/test_proxy_config.sh`. Fixtures inline in the temp dir (they are three lines each, not repo files): `server.properties` (`online-mode=true`), `config/paper-global.yml` with the generated `proxies: velocity: {enabled: false, online-mode: false, secret: ''}` shape, `config/FabricProxy-Lite.toml`, `spigot.yml` with `settings.bungeecord: true`, and `config/proxy-compatible-forge.toml` in its `[forwarding]` shape (`enabled = true`, `mode = "MODERN"`, `secret = ""`). Export `PROXY_ONLINE_MODE=true` for the cases that set the secret. Assert: with `VELOCITY_SECRET` unset the five files are byte-identical to the input; with it set, `server.properties` ends `online-mode=false`, Paper's three keys become `enabled: true` / `secret: '<the secret>'` / `online-mode: true` (mirroring the proxy, per the forwarding doc), `settings.bungeecord: false`, FabricProxy-Lite's `secret = "<the secret>"`, PCF's `secret = "<the secret>"` with `mode = "MODERN"` left alone, and `config/` and `server.properties` stay a *file* (never replaced by a directory); a second run is byte-identical.

- [x] **Step 2: Run it to confirm the new cases fail**

Run: `bash tests/test_proxy_config.sh` → FAIL naming the missing function.

- [x] **Step 3: Implement**

Same line-oriented style, guarded by `if [ -n "${VELOCITY_SECRET:-}" ]` at the top. `server.properties` is the one file that may not exist yet on a brand-new volume: write it with the single line `online-mode=false` when absent (vanilla/Paper merges defaults for missing keys and rewrites the whole file on its first save), but only ever *edit* `paper-global.yml`, `spigot.yml`, `FabricProxy-Lite.toml` and `proxy-compatible-forge.toml` when they exist — pre-creating them is the parse-error trap `containers/fabric/entrypoint.sh` already documents. Say that asymmetry in one comment line. Each mod's config is matched by its own key line (`secret` appears in two files with different syntax: TOML `secret = "…"` for both mods, YAML `secret: '…'` for Paper), so keep one small helper per syntax rather than one regex trying to cover both.

Wire all three entrypoints: source `/opt/lib/proxy-config.sh` after `plugin-seed.sh` and call `converge_backend_frontdoor /data` before `exec java` — after the `config` symlink is in place (fabric, neoforge). Add the `COPY` of the lib to `containers/papermc/Dockerfile`, `containers/fabric/Dockerfile` and `containers/neoforge/Dockerfile` with `--chown=1000:1000`, matching the `plugin-seed.sh` line.

- [x] **Step 4: Verify**

```bash
bash tests/test_proxy_config.sh
podman build -f containers/papermc/Dockerfile -t paper-tmp .  # args as in containers.yml
podman run --rm -e VELOCITY_SECRET=deadbeef --entrypoint sh paper-tmp -c \
  'mkdir -p /data/config && printf "online-mode=true\n" > /data/server.properties && \
   printf "proxies:\n  velocity:\n    enabled: false\n    online-mode: false\n    secret: \x27\x27\n" > /data/config/paper-global.yml && \
   . /opt/lib/proxy-config.sh && converge_backend_frontdoor /data && grep -q "online-mode=false" /data/server.properties && grep -q "deadbeef" /data/config/paper-global.yml'
```
Expected: both exit 0.

- [x] **Step 5: Commit**

```bash
git add containers/lib/proxy-config.sh containers/papermc/ containers/fabric/ containers/neoforge/ tests/test_proxy_config.sh
git commit -m "feat(containers): converge backend front doors for Velocity modern forwarding"
```

---

### Task 5: Both modded backends get their forwarding mod baked in

`FabricProxy-Lite` for `fabric`, `ProxyCompatibleForge` for `neoforge` — and because PCF tops out at
MC 26.2, this task also moves `NEOFORGE_VERSION` **down** from `26.3.0.115` to `26.2.0.95`. That is a
deliberate, decided pin change (design doc §Decided): the node has never held a world (verified 2026-11-30:
`/srv/neoforge/data` empty, no container, no local image), so there is nothing to downgrade. If that ever
stops being true, copy the world before landing this task.

**Files:**
- Modify: `containers/images.json` (add a plugin to `fabric` **and** `neoforge`; `fabric` `26.3-0.20.1-p1` → `-p2`; `neoforge` `26.3.0.115` → `26.2.0.95-p1` with its two `args`)
- Create: `tests/fixtures/modrinth_fabricproxy_lite.json`, `tests/fixtures/modrinth_proxy_compatible_forge.json`
- Test: extend `tests/test_resolver.py`

**Interfaces:**
- Consumes: `scripts/resolve_plugins.py` (loader map already contains `"fabric": "fabric"` and `"neoforge": "neoforge"`).
- Produces: resolved `install_as` jar names (upstream's own file names) that CI bakes under `/opt/bundled-mods` and `plugin-seed.sh` converges onto `/data/mods`.

- [x] **Step 1: Resolve it the way every other plugin is resolved**

```bash
uv run python scripts/resolve_plugins.py --help    # read the real interface, then resolve the new plugin
```
Two known-good resolutions (verified against the Modrinth API 2026-11-30; `install_as` is upstream's own file name, and `sha256` is computed by `sha256_of_url` because Modrinth publishes only sha1/sha512):

| image | plugin | version | `mc` | artifact url |
|---|---|---|---|---|
| `fabric` | `FabricProxy-Lite` | `2.12.0` | `["26.3"]` | `https://cdn.modrinth.com/data/8dI2tmqs/versions/CsEpiziv/FabricProxy-Lite-2.12.0.jar` |
| `neoforge` | `ProxyCompatibleForge` | `1.3.1` | `["26.2"]` | `https://cdn.modrinth.com/data/vDyrHl8l/versions/qiZ49HIW/proxy-compatible-forge-1.3.1.jar` |

FabricProxy-Lite 2.12.0 genuinely covers the pinned MC `26.3`, so it needs no `stale:` flag. PCF declares
`loaders = [forge, neoforge]` and game versions up to `26.2`, which is exactly why the loader pin moves.
Save both API responses as fixtures (`modrinth_fabricproxy_lite.json`, `modrinth_proxy_compatible_forge.json`,
shape of `modrinth_essentialsx.json`) and add `tests/test_resolver.py` cases that the resolver picks each
build over a `velocity`/`forge`-loader entry of the same name.

- [x] **Step 2: Move the two image revisions and the loader pin**

In `containers/images.json`: add each plugin to its image; `fabric` `26.3-0.20.1-p1` → `26.3-0.20.1-p2`;
`neoforge` version and `args.NEOFORGE_VERSION` `26.3.0.115` → `26.2.0.95`, `version` → `26.2.0.95-p1`, and
`args.NEOFORGE_SHA256` → `2805c5c90a31223815979aa9feaaf7fb3a1859d5c09cdd8d6c8a14442ab6f2a8` (that is
`neoforge-26.2.0.95-installer.jar.sha256` from `maven.neoforged.net`, published beside the artifact — read it
again rather than trusting this line, and note in the entry's comment where it came from). `scripts/ci_gate.py`
refuses a plugin set changed without a new `-pN`, and `test_plugins_declare_mc_for_their_image` refuses a
loader/`mc` mismatch, so both images only build if the pin and PCF's `mc` land in the same commit.

- [x] **Step 3: Verify the gate and the seed agree**

```bash
uv run pytest tests/test_resolver.py tests/test_manifest.py tests/test_ci_gate.py tests/test_verify_plugins.py -q
uv run python scripts/resolve_plugins.py --check containers/images.json   # if the script offers a check mode; otherwise re-resolve and diff by eye
```
Expected: all green; every `fabric` plugin entry carries a sha256.

- [x] **Step 4: Say why the loader sits a series behind, in the place a bump would start from**

One `note` on the `neoforge` image entry, in the voice of OPanel's existing `note`/`stale` pair: PCF covers
MC ≤ 26.2, NeoForge is pinned to `26.2.0.95` to match, upstream PR #94 is what would let the loader go back
to 26.3, and the `mc`-vs-loader test is what fails if someone bumps the loader alone. `stale: true` is the
wrong flag here — the plugin is current for the pinned loader, not trailing it.

- [x] **Step 5: Commit**

```bash
git add containers/images.json tests/fixtures/modrinth_fabricproxy_lite.json tests/fixtures/modrinth_proxy_compatible_forge.json tests/test_resolver.py
git commit -m "feat(containers): bake the forwarding mods, and pin NeoForge to what PCF supports"
```

---

### Task 6: `tasks/proxy.py` — deploy the proxy on VM 205

**Files:**
- Create: `tasks/proxy.py`
- Modify: `inventory/hosts.py` (uncomment the `velocity` host in `infra`)
- Test: `tests/test_proxy_task.py` (stub-pyinfra style of `tests/test_gameserver_deploy.py`)

**Interfaces:**
- Consumes: `proxy.py` helpers (Task 2), `render_quadlet.render_container_unit(..., env=...)` and `channel_for`/`pin`.
- Produces: on `10.10.10.52`, a `~/.config/containers/systemd/velocity.container` unit for `velocity:<channel>` with `Environment=` lines `PROXY_BIND`, `PROXY_SERVERS`, `PROXY_TRY`, `PROXY_ONLINE_MODE=true`, `PROXY_FORWARDING_MODE=modern`, `JAVA_MEMORY=1G`; `Memory=2g`; `/srv/velocity/data:/data:Z`; and `/srv/velocity/data/forwarding.secret` (0600).

- [x] **Step 1: Write the failing test**

`tests/test_proxy_task.py`: reuse `test_gameserver_deploy.py`'s stub-pyinfra harness (same `deploy_ops` shape, pointed at `tasks/proxy.py` with `host.name = "velocity"`). Assert the emitted ops include: the unit text containing `Image=ghcr.io/jcpowermac/pumpkin-fleet/velocity:` and each `Environment=PROXY_…` line with the `name=ip:port` list built from the pins; `Memory=2g` and `JAVA_MEMORY=1G` together; `Volume=/srv/velocity/data:/data:Z`; the `ensure_secret_cmd()` string; and **no** occurrence of the secret's value. Assert the task pings `10.10.10.52:24587` with `scripts/mc-ping.py` after start.

- [x] **Step 2: Run to confirm it fails**

Run: `uv run pytest tests/test_proxy_task.py -q` → fails to import/collect `tasks/proxy.py`.

- [x] **Step 3: Implement `tasks/proxy.py`**

Follow `tasks/gameserver.py`'s shape and comment style, dropping everything world-disk: `loginctl enable-linger`, `files.directory`, `podman image exists … || podman pull`, `mkdir -p ~/.config/containers/systemd`, `_push` of the unit, `render_quadlet.handover_command("velocity")`, `systemctl --user daemon-reload && systemctl --user start velocity.service`, the same "a Condition-skip is not a failure" active-check afterwards, `podman-auto-update.timer` enable, then `ensure_secret_cmd()` and the mc-ping. Name the plugin-check absence in one comment: `velocity` declares `"plugins": []`, so `verify-plugins.py` has nothing to check for this node.

- [x] **Step 4: Run the tests**

Run: `uv run pytest tests/test_proxy_task.py tests/test_gameserver_deploy.py -q` → PASS.

- [x] **Step 5: Commit**

```bash
git add tasks/proxy.py inventory/hosts.py tests/test_proxy_task.py
git commit -m "feat(fleet): deploy the Velocity proxy as a quadlet container on VM 205"
```

---

### Task 7: `tasks/gameserver.py` gives a proxied node its secret, or refuses

**Files:**
- Modify: `tasks/gameserver.py`, `configs/pins.env` (no new keys — `PROXY_NODES` from Task 2)
- Test: extend `tests/test_gameserver_deploy.py`

**Interfaces:**
- Consumes: `proxy.proxy_nodes()`, `proxy.fetch_secret(pin("IP_VELOCITY"))`, `proxy.proxy_online_mode()` (Task 2 — returns the literal `true` the two configs must agree on).
- Produces: for a node in `PROXY_NODES`, `Environment=VELOCITY_SECRET=<hex>` and `Environment=PROXY_ONLINE_MODE=true` in the unit; for a node not in the list, neither — the entrypoints then no-op and the node behaves exactly as it does today.

- [x] **Step 1: Write the failing tests**

In `tests/test_gameserver_deploy.py`, extend `deploy_ops` with a `proxy_nodes: list[str] | None = None` and `secret: str | None = "deadbeef"` argument pair that stubs `proxy.fetch_secret`, then assert three cases: `proxy_nodes=["plugins"]` → the unit text carries both `Environment=VELOCITY_SECRET=deadbeef` and `Environment=PROXY_ONLINE_MODE=true`; `proxy_nodes=[]` → neither appears, and no op mentions `VELOCITY_SECRET` at all; `proxy_nodes=["plugins"]` with `secret=None` → `SystemExit` whose message names `10.10.10.52`, says the node was **not** started, and quotes `PROXY_NODES`.

- [x] **Step 2: Run to confirm they fail**

Run: `uv run pytest tests/test_gameserver_deploy.py -q` → the three new cases FAIL.

- [x] **Step 3: Implement**

Fetch the secret **before** any op that could start the container, and raise `SystemExit` on failure — this is Review Focus 1, and the repo's precedent for refusing-with-a-name is the world-disk guard block just above. Pass the two pairs as `env=` into the existing `render_container_unit` call, and put one comment line on the unit explaining that a node absent from `PROXY_NODES` gets no secret by design, because a server with `online-mode=false` and no proxy signing its logins is the hole the security doc is about. Nothing else changes on the node: no firewall, no new unit.

- [x] **Step 4: Run the tests**

Run: `uv run pytest tests/test_gameserver_deploy.py tests/test_render_quadlet.py -q` → PASS.

- [x] **Step 5: Commit**

```bash
git add tasks/gameserver.py tests/test_gameserver_deploy.py
git commit -m "feat(fleet): hand proxied nodes their forwarding secret, or refuse"
```

---

### Task 8: `scripts/fleet/30-create-proxy.sh` — build VM 205

**Files:**
- Create: `scripts/fleet/30-create-proxy.sh`
- Test: extend `tests/test_create_nodes_render.sh` (or a sibling `tests/test_create_proxy_render.sh`)

**Interfaces:**
- Consumes: `templates/fleet.ign.butane`, `configs/pins.env` (`VMID_VELOCITY`, `IP_VELOCITY`, `PROXY_MEM_MB`, `PROXY_CORES` — add these two pins next to the SPIKE shape pins, values `4096` and `2`).
- Produces: a running VM 205 named `velocity`, `10.10.10.52`, rebasing on `pumpkin-os:<channel>` at first boot, and rendered files under `build/nodes/velocity.{butane,ign}`.

- [x] **Step 1: Write the failing test**

Assert `bash scripts/fleet/30-create-proxy.sh --render-only` writes `build/nodes/velocity.butane` and a JSON-parseable `build/nodes/velocity.ign`, contacts nothing (`ssh`/`qm` stubbed out with a `PATH` shim as `tests/test_create_nodes_render.sh` does), leaves the sssd bind fields empty, and prints an `OK:` line naming VMID 205. Also assert the script never reaches the data-disk machinery: `grep -qE 'mcdata|FLEET_DATA_DEV|scsi1' scripts/fleet/30-create-proxy.sh` must find nothing, because a proxy has no world to protect.

- [x] **Step 2: Run to confirm it fails**

Run: `bash tests/test_create_nodes_render.sh` → FAIL (no such script).

- [x] **Step 3: Implement**

Copy the create/destroy body from `20-create-nodes.sh`'s heredoc (same `qm create` flags, `import-from` the pinned qcow2, `--cicustom`, `--ciupgrade 0`, `--ipconfig0`), for the single VMID/name/IP triple. The script's header comment must state why this is not a fifth entry in `20-create-nodes.sh`'s `NODES`: that loop's pre-flight refuses until a node's *world* is provably on a host-owned zvol, and a proxy has no world to prove — the fleet's most dangerous guard stays about worlds. Note in the same comment that 205 deliberately gets no `scsi1`, and what that costs (the forwarding secret is regenerated on a rebuild, so proxied nodes must be re-deployed after one).

- [x] **Step 4: Verify the render**

```bash
bash scripts/fleet/30-create-proxy.sh --render-only && python3 -m json.tool build/nodes/velocity.ign >/dev/null
bash tests/test_create_nodes_render.sh
```
Expected: `OK: VMID 205 …`, JSON valid, test green.

- [x] **Step 5: Commit**

```bash
git add scripts/fleet/30-create-proxy.sh tests/
git commit -m "feat(fleet): create the Velocity VM (205) without the world-disk pre-flight"
```

---

### Task 9: Ship the proxy for real

Publish `velocity:stable`, create the VM, deploy, prove the port.

- [x] **Step 1: Seed the channel (a retag, not a build)** — DONE, twice, and the second time was the plan's fault

Seeding `stable` from the digest of the *published* `4.3.1-45` retags bytes that have no `default-velocity.toml` and no converge (Task 3 changed that image's Dockerfile after `4.3.1-45` was published, and a published tag is never re-pushed). `velocity` therefore moved to `4.3.1-45-p1` and then `-p2` (the forced-hosts fix, spike-notes §22), each published by CI and then promoted: `gh workflow run containers.yml -f image=velocity -f digest=<digest> -f target_tag=stable`. `velocity:stable` is now `sha256:8de62a96beb73dfef3ad618f96436faa20bf51a2773517063a6a2ea461f55f43`.

Per `containers/README.md` §"Seeding a channel costs no build", read the digest of the published `4.3.1-45` tag and retag `stable` to it:

```bash
PREFIX=ghcr.io/jcpowermac/pumpkin-fleet IMAGE=velocity TARGET_TAG=stable \
  DIGEST=<docker-content-digest of 4.3.1-45> bash scripts/promote.sh
```
Expected: `promote.sh` accepts it as one of the image's published tags. Verify: the tags list now contains `stable` (`curl -s -H "Authorization: Bearer $(curl -s "https://ghcr.io/token?scope=repository:jcpowermac/pumpkin-fleet/velocity:pull" | sed -n 's/.*"token":"\([^"]*\)".*/\1/p')" https://ghcr.io/v2/jcpowermac/pumpkin-fleet/velocity/tags/list`).

- [x] **Step 2: Merge the image changes and let CI publish the current tags** — DONE

Merged as PR #2 (`373aaec`), CI green. Published: `velocity 4.3.1-45-p1`/`-p2`, `papermc 26.3-258-p3`, `fabric 26.3-0.20.1-p2`, `neoforge 26.2.0.95-p1`, each also moving `stable-next`. Two gate defects surfaced here: a declared `neoforge` downgrade had no way past `ci_gate`, and `build` is keyed to the commit that *changes* `images.json`, so a later push that fixes a test cannot republish the same version — that needs `gh workflow run containers.yml -f image=<name>`.

The `containers` workflow must publish `4.3.1-45-stable-next`-equivalent tags for the velocity/papermc/fabric Dockerfile and images.json changes from Tasks 3–5. Record the published digests here. Expected: three image builds green, `ci_gate` gate passing.

- [x] **Step 3: Create VM 205 and wait for the rebase** — DONE (2 cores / 4096 MB / 40 G, `10.10.10.52/24`, no `scsi1`)

The rebase failed first: **`pumpkin-os:stable` did not exist** (ghcr served `:latest` and dated builds only), so `fleet-provision.service` died with `reading manifest stable … manifest unknown` on 205 *and* on the rebuilt 201. Seeded it with this repo's own dispatch — `gh workflow run os.yml -f digest=sha256:4a1b877f8ad5d119a3c296d364f261e608cb787753956073124cf8079e438db3` (that is `:latest` = `20261130-45`) — then `systemctl restart fleet-provision.service`; both nodes rebased and rebooted, no VM was re-created.

```bash
bash scripts/fleet/30-create-proxy.sh
ssh root@172.31.12.99 qm status 205
ssh core@10.10.10.52 'rpm-ostree status'   # until it names ghcr.io/jcpowermac/pumpkin-os:<channel>
```
Expected: VM running, then the rebase landed. `docs/spike-notes.md` §rebase section applies: an unchanged ref is a no-op, rebase by digest if needed.

- [x] **Step 4: Deploy and verify the proxy** — DONE

Verified on 205: `velocity.service` active, container `Up`, log `Done (0.62s)!`, `ss` shows `*:24587`, `mc-ping` answers `Velocity 1.7.2-26.3` with `players.online 0`, and `velocity.toml` reads `bind = "0.0.0.0:24587"`, `online-mode = true`, `player-info-forwarding-mode = "modern"`, `lobby = "10.10.10.54:25565"` (+ the other three), `try = ["lobby"]`. The first four deploys did **not** reach that: Velocity exited in 1.6 s over the forced hosts its own default config ships (spike-notes §22), which `systemd` reported only as `restart counter is at 15` / `start-limit-hit`. A second gap turned up from the
laptop: uCore's default firewalld zone has only ssh and cockpit, so the proxy answered on its own loopback and
refused the LAN — `tasks/proxy.py` now opens `PROXY_PORT` the way `tasks/gameserver.py` opens 25565.

```bash
uv run pyinfra inventory/hosts.py --limit velocity tasks/proxy.py
ssh core@10.10.10.52 'stat -c "%a %n" /srv/velocity/data/forwarding.secret; grep -E "^(bind|online-mode|player-info-forwarding-mode)" /srv/velocity/data/velocity.toml; sed -n "/^\[servers\]/,/^\[/p" /srv/velocity/data/velocity.toml'
python3 scripts/mc-ping.py 10.10.10.52 24587
```
Expected: `600` on the secret; `bind = "0.0.0.0:24587"`, `online-mode = true`, `player-info-forwarding-mode = "modern"`; a `[servers]` body of exactly the four nodes at `:25565` and `try = ["lobby"]`; mc-ping answers (its exit 0 path). The proxy's log must show `Listening on …:24587`, and the container must not be `unhealthy`.

`[servers]` lists all four nodes even before any of them is proxied, and that is deliberate: with no routing plugin the only entry point is `try`, so an unproxied entry is a name in a list and nothing more. Do not "fix" this by trimming the list per `PROXY_NODES` — a player bounced off a server would then have nowhere to fail over to.

- [x] **Step 5: Confirm no pin changed** — DONE for the proxy; `PROXY_NODES` then changed in Task 10

`VMID_VELOCITY`/`IP_VELOCITY`/`PROXY_*` are the only pins Task 9 needed. Later in the same session the operator cut `lobby` over, and two pins the plan did not anticipate had to be set for the rebuild to deploy at all: `FLEET_DATA_DEV` (never set on this fleet before) and `SRV_ROOT` (uCore's `/srv` symlink, spike-notes §23).

`git diff configs/pins.env` is expected to be empty here: the unit follows `velocity:stable` by tag and `AutoUpdate=registry` does the moving, so the only pins this plan touches are the ones Task 2 added. `PROXY_NODES` stays empty: adding node names to it is the operator's deployment decision, not a step in this plan.

---

### Task 10: The per-node checklist — run this when you deploy a node

Not a schedule: the operator adds a name to `PROXY_NODES` and deploys it whenever they choose, and this is what "green" means afterwards. `plugins` (the `CANARY_NODE`) is the natural first because the fleet already trusts it least.

- [x] **Step 1: Prove the node runs its declared image before proxying it** — DONE for `lobby`, not yet for `plugins`

The plan assumed the old `plugins` node still existed; on 2026-11-30 the fleet was destroyed and is being rebuilt one node at a time, so `lobby` went first (a fresh `papermc:stable` node, not the retired `pumpkin` image — the note below is superseded). `tasks/verify.py` has not been run yet: it needs the plugin verdict units, which a deploy installs.

```bash
uv run pyinfra inventory/hosts.py --limit plugins tasks/verify.py
```
Expected: `ok` verdict, and `podman ps` showing `papermc:<something the canary channel publishes>`. If it shows a running container on an old tag, deploy first: `uv run pyinfra inventory/hosts.py --limit plugins tasks/gameserver.py`. ~~Do not proxy `lobby` in this plan~~ — **superseded 2026-11-30**: the node was destroyed and rebuilt, and `lobby` now runs `papermc:stable` like the table in `docs/operations.md` §1 says it always should.

- [x] **Step 2: Prove the proxy can reach the backend port** — DONE for the backend that exists (`lobby`): it answers its own status ping on `10.10.10.54:25565` from outside the node, and the proxy's `[servers]` entry points at it. The `</dev/tcp/10.10.10.55/25565` probe below needs `plugins`, which does not exist yet.

```bash
ssh core@10.10.10.52 'timeout 3 bash -c "</dev/tcp/10.10.10.55/25565" && echo proxy-can-reach-backend'
```
Expected: `proxy-can-reach-backend`. If this fails, the cause is network-level (VLAN/routing/NAT) and this plan has no lever on it — that half belongs to the operator's firewall work.

- [x] **Step 3: Deploy the node (operator's decision)** — DONE for `lobby`

`PROXY_NODES=lobby`, committed, deployed. The deploy reported the secret by path only; the container restarted; `{data_dir}` mounted from the zvol first (which needed `SRV_ROOT`, spike-notes §23).

Add the node's name to `PROXY_NODES` in `configs/pins.env`, commit, then `uv run pyinfra inventory/hosts.py --limit <node> tasks/gameserver.py`.
Expected: the deploy reports the secret it pushed **by path, never by value**, the container restarts, and `tasks/verify.py` still says `ok` for the node.

- [x] **Step 4: Verify both directions** — DONE for `lobby`, and the login half is not

`10.10.10.52:24587` answers; `10.10.10.54:25565` answers; `/var/srv/lobby/data/server.properties` is `online-mode=false`; `spigot.yml` is `bungeecord: false`; `paper-global.yml` has `velocity.enabled: true`, `online-mode: true` and a `secret:` that hashes to the same value as the proxy's `forwarding.secret` — compare **newline-stripped** content, because hashing the file includes its trailing newline and reads as a mismatch. The direct-login rejection ("Invalid velocity message received") has NOT been proved: that needs a real client, i.e. Step 5.

```bash
python3 scripts/mc-ping.py 10.10.10.52 24587                        # through the proxy: must answer
python3 scripts/mc-ping.py 10.10.10.55 25565                        # direct status: still answers
ssh core@10.10.10.55 'grep -E "^online-mode=" /srv/plugins/data/server.properties; grep -A3 "velocity:" /srv/plugins/data/config/paper-global.yml'
```
Expected: proxy ping answers; `online-mode=false` and `secret: '<hex>'` (non-empty) on the node; `proxies.velocity.online-mode: true` mirroring the proxy.

**A direct *status* ping still answering is expected, not a failure** — the status endpoint is unauthenticated, and that is precisely the half the operator's firewall covers. What must now fail is a direct **login**: a client pointed straight at `10.10.10.55:25565` is rejected by the forwarding check ("Invalid velocity message received" on Paper) rather than admitted as an impostor. Prove that with a real client, and record the exact rejection text — it is the sentence a future operator will grep for.

- [ ] **Step 5: Log in through the proxy, once, by hand**

With a real client against `10.10.10.52:24587`, confirm the join works, the tab list shows the player's real name, and the server-side log shows the player's **real** IP rather than `10.10.10.52`. Record the outcome (including the exact kick message if it fails) in `docs/spike-notes.md` as a new section — this is the first time the fleet does modern forwarding, and its symptoms need recording.

- [ ] **Step 6: Repeat per node, and remember what `lobby` and `neoforge` need first** — `lobby` is done; `plugins`, `vanilla`, `neoforge` do not exist as VMs yet

`scripts/fleet/20-create-nodes.sh --only <node>` now creates one node (and its zvol) without touching the others, so "per node" is one command, one `PROXY_NODES` line, one deploy.

Nothing here is a gate on another node: each is one pin line plus one deploy. `lobby` needs to be off the retired `pumpkin` image first (it still runs `pumpkin:0.2.2-26.3-26.60`), and `neoforge` needs Task 11's answer.

---

### Task 11: Prove the NeoForge chain before the node depends on it

> **Step 2 is blocked on Task 9** (it needs the live proxy on VM 205) and on a human at a real Minecraft client. Step 1 passed and found two defects, recorded in docs/spike-notes.md §18-§20 and the SDD ledger.

Task 5 already pins `neoforge` to `26.2.0.95` + Proxy Compatible Forge 1.3.1 (design doc §Decided), so this
is not research — it is the throwaway proof that the pin works, on a laptop, before a live node is
redeployed. `podman run` only: no VM touched, no image published.

- [x] **Step 1: Run the pinned image with the pin's mod, locally**

```bash
# args exactly as containers.yml passes them for this image, i.e. NEOFORGE_VERSION=26.2.0.95 + its sha256
podman build -f containers/neoforge/Dockerfile -t nf-pcf .
mkdir -p /tmp/nfspike
timeout 300 podman run --rm -v /tmp/nfspike:/data -e EULA=true -e VELOCITY_SECRET=deadbeef \
  --entrypoint sh nf-pcf -c 'ls -l /data/mods; timeout 240 java @libraries/net/neoforged/neoforge/*/unix_args.txt nogui' 2>&1 | tail -50
```
Expected: `proxy-compatible-forge-1.3.1.jar` present in `/data/mods` because `plugin-seed.sh` put it there,
PCF loaded without the `NoSuchFieldError`, and `config/proxy-compatible-forge.toml` written with
`secret = "deadbeef"` by `converge_backend_frontdoor`. A crash here means Task 5's pin is wrong, and it stops
the plan rather than becoming a workaround.

- [ ] **Step 2: Join it through the live proxy, once**

Point the proxy at the local container by hand — add a `[servers]` entry in `/srv/velocity/data/velocity.toml`
and run `/velocity reload`. A spike may hand-edit the proxy; it must not hand-edit a game node the automation
owns. Join through `10.10.10.52:24587` and confirm the join succeeds and the server log shows the player's
real IP and UUID, not the proxy's.

- [x] **Step 3: Record it** in `docs/spike-notes.md` as a symptom-first section — "NeoForge behind Velocity:
what works, and the `NoSuchFieldError: ModConfig$Type COMMON` you get if the loader is bumped past PCF's
MC 26.2 ceiling" — with the exact lines, the two pins, and the one-commit upgrade path back to 26.3.

---

### Task 12: Docs

**Files:**
- Modify: `docs/operations.md`, `containers/README.md`, `docs/plan.md`, `AGENTS.md`

- [x] **Step 1: `docs/operations.md`** — ~~flip the 205 row in §1's fleet table from *not built yet* to its real state~~ **left saying the VM does not exist yet**, because Task 9 has not created it; the runbook, the diagram and the command reference are all in (`velocity` image, channel); add the proxy to §2's infrastructure diagram, with the LAN port split (clients → `.52:24587`, proxy → `10.10.10.5x:25565`); and add a "Day-2: Velocity" runbook with exactly these five recipes, in the doc's existing imperative voice:
  1. **Proxy a node:** add its name to `PROXY_NODES`, commit, deploy it, run Task 10's checklist.
  2. **Roll a node back:** remove the name, commit, redeploy — **and then set `online-mode=true` in `/srv/<node>/data/server.properties` by hand**, because the converger deliberately never rewrites an unproxied node's config, so the stale `false` and old secret survive. Say why in the same breath.
  3. **Rotate the forwarding secret:** `rm /srv/velocity/data/forwarding.secret`, redeploy the proxy, redeploy every node in `PROXY_NODES`.
  4. **The proxy's VM was rebuilt:** the secret is regenerated (205 has no data zvol by design), so redeploy the proxied nodes; the symptom in the meantime is every player kicked with invalid forwarded data.
  5. **What protects a proxied node:** the forwarding secret — a direct login is rejected. A direct *status* ping still answers, and closing the port is a firewall/NAT decision that lives outside this repo.

  Add to the command reference: `python3 scripts/mc-ping.py 10.10.10.52 24587` and `sed -n "/^\[servers\]/,/^\[/p" /srv/velocity/data/velocity.toml`.

- [x] **Step 2: `containers/README.md`** — the `24587` bullet becomes true, with one line on why the image now ships `default-velocity.toml` (config-version must match the jar) and what the entrypoint converges. Update the version table's `neoforge` row to `26.2.0.95-p1` and say, in that table and in the bumping-a-server section, that **the loader and Proxy Compatible Forge move together** and which test enforces it — that table is where someone looks when they want to bump a server.

- [x] **Step 3: `docs/plan.md`** — mark Task 5 and Task 7 Step 6 superseded by this plan, with a banner in the style of Task 8's DESCOPED note: those steps hand-edited `velocity.toml` on legacy LXC 101, which AGENTS.md forbids touching. Its Global Constraints line "NeoForge server: … server port 24567" is stale twice over: the pin is `26.2.0.95` (MC 26.2, to match Proxy Compatible Forge) and the backend port is **25565**, with modern forwarding via PCF rather than a fabric connector.

- [x] **Step 4: `AGENTS.md`** — the fleet line "4 uCore game VMs (201-204)" gains 205; add two gotchas: `PROXY_NODES` is the pin that decides who is behind the proxy (a listed node refuses to deploy when the proxy secret is unreadable, on purpose), and Velocity's shipped default is `player-info-forwarding-mode = "NONE"`, so "the proxy is up" says nothing about forwarding — grep the node's `velocity.toml`.

- [x] **Step 5: Verify docs and tests together, then commit**

```bash
uv run pytest -q && for t in tests/test_*.sh; do bash "$t" || exit 1; done
```
Expected: all green (`tests/test_docs.py` checks doc references — follow its assertions if it fails). Commit with `docs(fleet): record the Velocity integration and its runbook`.
