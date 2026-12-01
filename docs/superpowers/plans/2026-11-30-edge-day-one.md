# Fleet edge day one Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Put an unprivileged traefik LXC at `10.10.10.10` in front of the fleet, holding its own Let's Encrypt certificates over HTTP-01, and publish `auth.schcal.org` → authentik — with no route gated yet.

**Architecture:** Two new host-side scripts (create the LXC; deploy config from `configs/traefik/` with `pct push`), because the container has no sshd and the fleet already administers LXCs through `pct`. traefik is one Go binary under `traefik.service`, its config wholly owned by git, its only mutable state `acme.json`.

**Tech Stack:** Proxmox `pct`, Debian 13 LXC + a pinned GitHub-release traefik binary, traefik v3 static + file-provider config, Let's Encrypt HTTP-01, bash, pytest/bash tests.

**Spec:** `docs/superpowers/specs/2026-11-30-edge-day-one-design.md`

## Status (2026-11-30)

**Tasks 1–4 done. Task 5 was skipped by the operator, and Task 6's route is live.**

`auth.schcal.org` has been published with a **production** certificate (issuer `CN=YR2`, SAN
`DNS:auth.schcal.org`, 90 days) without TOTP/MFA being enrolled — an explicit operator decision, so
the login page is single-factor and reachable from the internet. Task 5 stays open: enroll TOTP and
require MFA, or stop publishing. `scripts/fleet/40-deploy-edge.sh` with no flags now *removes*
`/etc/traefik/dynamic/routers.yml`, so "unpublish" is one command and does not depend on remembering
where the file lives.

- **1 Pins, 2 `35-create-edge.sh`, 3 `configs/traefik` + `40-deploy-edge.sh`** — as written, with the
  three deltas below. `tests/test_edge_create.sh` stubs `ssh` and covers: an existing 106 is refused
  without destroying, `--dry-run` names every hardening flag and touches nothing, a clean run asserts
  all four properties, `features: nesting=1` fails the run, a missing Debian template stops it before
  `pct create`, and the shipped body verifies the binary's sha256 and removes sshd.
- **4 Built on pve3.** Legacy CT 106 destroyed (operator's call, no backup). New LXC 106 from
  `debian-13-standard_13.1-2`, unprivileged, `onboot: 1`, `nesting=0`, no `mp0:`, 1 vCPU / 1024 MB /
  4 GB on `pool`, `10.10.10.10/24` via `vmbr1`. traefik **3.8.0** (`sha256 266f4b02…742bd6`) at
  `/usr/local/bin/traefik`, running as the `traefik` user with `AmbientCapabilities=CAP_NET_BIND_SERVICE`,
  `ProtectSystem=strict`, `NoNewPrivileges`. Listeners: `*:80`, `*:443` and postfix on loopback :25 —
  nothing else. `http://` answers **308** to https; `https://` answers **404** (no routers); `:8080` is
  closed. `/etc/traefik/traefik.yml` is `root:traefik 640` because it carries the ACME address.

**Three places the build parted from this plan** (all recorded in the spec's *Amendment at
implementation*, which is the authority):

1. community-scripts' installer could not be driven over ssh — its confirmation reads `/dev/tty` and it
   exits `User exited script`, creating nothing. The create script now builds the container itself and
   installs a **pinned, sha256-verified** GitHub-release binary, which the installer cannot do (it takes
   `latest`).
2. traefik 3.8 has no `validate` subcommand, so Task 3's "validate before restart" is a **start-and-verify
   with rollback**: the previous config is kept at `/etc/traefik/traefik.yml.prev` and restored if the unit
   is not `active` 2 s after the restart.
3. `openssh-server` is removed at build time (the plan's own architecture line already said the container
   has no sshd; the Debian standard image disagrees until you take it out).

**Proven before publishing** (on `www.schcal.org`, a name that already pointed here and served
nothing, with the staging CA so no production rate limit was spent): Let's Encrypt reached in through
the NAT on port 80, the challenge beat the `web → websecure` redirect, and a certificate was issued and
served for the SNI. The probe router was deleted and `acme.json` removed, so production started clean.

**Remaining (Task 7):** the embedded-proxy outpost with `authentik_host: https://auth.schcal.org` and a
`fleet-forward-auth` provider, which no route uses yet — that is what OPanel and future routes attach to. The ACME address lives in `/root/acme-email` on CT 150 (0600) and in no commit.

## Global Constraints

- VMID **106**, name `traefik`, static `10.10.10.10/24`, gateway `10.10.10.1`, bridge `vmbr1`.
- HTTP-01 only. **No wildcard, no DNS provider, no DNS token.**
- **The ACME account address never enters the repo.** It lives in `/root/acme-email` in CT 150 (0600) and is fetched at deploy time.
- traefik serves **only** 80 and 443: no `api`, no `dashboard`, no third entrypoint, no router on `web`.
- The container is created `unprivileged=1`, `features` with **no `nesting`**, and no `mp0:` mount.
- **No router exists that reaches authentik until the operator has enrolled TOTP and set MFA required.** That is a gate, not a step order preference.
- The community-scripts updater is never the routine upgrade path; `TRAEFIK_VERSION` in `pins.env` records what is installed.
- `tests/test_docs.py` fails if `docs/operations.md` does not name every script — both new scripts get documented in the task that creates them.

## Review Focus

- **A CT 150 that cannot be read** — the deploy must stop with a named cause rather than ship a config whose `email:` line is empty (an empty ACME email is an account you cannot recover).
- **An installer that chose a different config path or `ExecStart` than expected** — writing our static file where the unit does not read it produces a healthy-looking traefik running the installer's defaults, dashboard included.
- **An existing 106** — a second run must refuse, not destroy, because `acme.json` and the issue counters live there.
- **A stale `ExecStart` with `--api.dashboard`** carried over from the installer — verification must prove 8080 is closed, not assume the YAML said so.
- **Plain HTTP** — anything answering on `:80` other than the ACME challenge and a redirect is a cleartext admin door.

---

### Task 1: Pins

**Files:**
- Modify: `configs/pins.env` (append a `--- Edge (LXC 106) ---` block)

- [ ] **Step 1: Add the block**, values verbatim:

```sh
# --- Edge (LXC 106, docs/superpowers/specs/2026-11-30-edge-day-one-design.md) ---
VMID_TRAEFIK=106
EDGE_BRIDGE=vmbr1
EDGE_CPU=1
EDGE_MEM_MB=1024
EDGE_DISK_GB=4
# What `traefik version` reports on 106. The installer always fetches GitHub latest, so this is
# the fleet's only pin for it: an upgrade is a deliberate act that ends by changing this line.
TRAEFIK_VERSION=3.6.5
```

- [ ] **Step 2: Check it sources cleanly and commit**

Run: `bash -n configs/pins.env && grep -c '^VMID_TRAEFIK=106$' configs/pins.env` → `1`
Run: `git add -p configs/pins.env && git commit -m "chore(pins): the edge box pins"`

### Task 2: `35-create-edge.sh`

**Files:**
- Create: `scripts/fleet/35-create-edge.sh`
- Create: `tests/test_edge_create.sh`
- Modify: `docs/operations.md` (name the script in §6's command table)

**Interfaces:**
- Consumes: `configs/pins.env` (`PVE_HOST`, `VMID_TRAEFIK`, `IP_TRAEFIK`, `FLEET_GW`, `EDGE_*`).
- Produces: LXC 106 running `traefik.service`; `--dry-run` prints the remote commands and changes nothing; exit 0 only when all four assertions pass.

- [ ] **Step 1: Write the failing tests** in `tests/test_edge_create.sh`, following `tests/test_create_nodes_render.sh`'s stub-`ssh` shape (a `calls.log`, a canned reply per command, `fail()` on mismatch):
  - `test_it_refuses_when_the_ct_exists` — stub `pct status 106` → `running`/`stopped`; expect non-zero exit, the message to name VMID 106, and **no `pct destroy` anywhere in `calls.log`**.
  - `test_dry_run_names_every_hardening_flag` — expect the printed command to contain `--CTID 106`, `-IP4 10.10.10.10/24`, `-GW 10.10.10.1`, `-BR vmbr1`, `-unprivileged 1`, `-features nesting=0`, `-onboot 1`, and to touch nothing (`calls.log` empty).
  - `test_it_never_prints_the_acme_address` — put `acme-canary@example.invalid` in the stubbed `/root/acme-email` source; assert that string appears nowhere in output.
  - `test_nesting_in_the_final_config_fails_the_run` — canned `pct config 106` carrying `features: nesting=1`; expect non-zero exit naming `nesting`.

- [ ] **Step 2: Run them, confirm they fail** — `bash tests/test_edge_create.sh` → first failure names the missing script.

- [ ] **Step 3: Write the script.** Structure, in this order, each guard before any remote change:
 1. source `configs/pins.env`; refuse unless `command -v butane`-style preflight finds `ssh`;
 2. `ssh "$PVE_HOST" pct status "$VMID_TRAEFIK"` — anything but an explicit "does not exist" is a refusal (mirror `30-create-proxy.sh`'s refusal wording and its why-comment);
 3. read `/root/acme-email` from CT 150 the way `20-create-nodes.sh` reads `/root/ldap-user-password` (raw `pct exec 150 cat …`, split locally), and **fail if empty** — an ACME account with no reachable address cannot be recovered;
 4. build the installer command: `curl -fsSL https://community-scripts.org/api/scripts/traefik.py` is wrong — the real entry point is the raw installer; take the URL from the script's own docs page at implementation time and pin it in a comment. Pass `--CTID "$VMID_TRAEFIK" --hostname traefik -CPU -RAM -HD -BR "$EDGE_BRIDGE" -IP4 "$IP_TRAEFIK/24" -GW "$FLEET_GW" -unprivileged 1 -features nesting=0 -onboot 1 -store "$PVE_VM_STORAGE"`;
 5. `--dry-run` prints step 4's command and exits before any `ssh`;
 6. after create, `pct config "$VMID_TRAEFIK"` and assert: `unprivileged: 1`, no `nesting`, no `mp0:`, `onboot: 1`; print each assertion's result; non-zero on any miss.

- [ ] **Step 4: Run the tests, pass** — `bash tests/test_edge_create.sh` → `ok`.

- [ ] **Step 5: Name the script in `docs/operations.md` §6**, run `python3 -m pytest tests/test_docs.py -q` → pass, commit both files.

### Task 3: Config in git + `40-deploy-edge.sh`

**Files:**
- Create: `configs/traefik/traefik.yml`
- Create: `configs/traefik/dynamic/routers.yml`
- Create: `scripts/fleet/40-deploy-edge.sh`
- Create: `tests/test_edge_config.py`
- Modify: `docs/operations.md`

**Interfaces:**
- Consumes: `configs/pins.env`, `/root/acme-email` in CT 150.
- Produces: on 106 — `/etc/traefik/traefik.yml`, `/etc/traefik/dynamic/`, `acme.json` untouched; `traefik validate` green; `--with-routers` also deploys `dynamic/routers.yml`.

- [ ] **Step 1: Write the failing config test** `tests/test_edge_config.py` (text/regex assertions, no yaml dependency needed): the static file contains `httpChallenge` and `entryPoint: web`, `storage: /etc/traefik/acme.json`, and **contains none of** `api:`, `dashboard:`, `ping:`; `routers.yml` has exactly one router with `Host(` + backtick + `auth.schcal.org`, `entryPoints: [websecure]`, `certResolver: le`, `url: http://10.10.10.53:9000`, and no router naming `web` as its entrypoint.

- [ ] **Step 2: Run it, fail** — `python3 -m pytest tests/test_edge_config.py -q`.

- [ ] **Step 3: Write the two files.** Static: `entryPoints.web` (`:80`) with `http.redirections.entryPoint {to: websecure, scheme: https}`; `entryPoints.websecure` (`:443`); `providers.file {directory: /etc/traefik/dynamic, watch: true}`; `log.level: INFO`; `accessLog.filePath: /var/log/traefik/access.log`; and

```yaml
certificatesResolvers:
  le:
    acme:
      email: ${ACME_EMAIL}
      storage: /etc/traefik/acme.json
      caServer: https://acme-v02.api.letsencrypt.org/directory
      httpChallenge: {entryPoint: web}
```

 `routers.yml` per the design doc §traefik, plus the `security` (HSTS 31536000, `sslRedirect`) and `auth-ratelimit` (average 10 / burst 30) middlewares. `ACME_EMAIL` is substituted at deploy time; the committed file carries the literal placeholder.

- [ ] **Step 4: Run the test, pass.**

- [ ] **Step 5: Write `40-deploy-edge.sh`**: fetch and refuse-on-empty the ACME address; render the static config locally into `build/edge/traefik.yml` (never committing the rendered copy); **read `systemctl cat traefik` on 106 first and assert the unit's `--configFile`/arguments point at `/etc/traefik/traefik.yml`, refusing otherwise** (Review Focus); `pct push` both files; `pct exec 106 -- traefik validate --configFile=/etc/traefik/traefik.yml` **before** `systemctl restart traefik`; then print `ss -tlnp` output and `traefik version`. `--with-routers` adds the push of `dynamic/routers.yml`. Any `validate` failure leaves the previous config running.

- [ ] **Step 6: Name it in `docs/operations.md` §6, run `pytest tests/test_docs.py -q`, commit.**

### Task 4: Build it (live)

**Files:** none (host state), plus `configs/pins.env` if `TRAEFIK_VERSION` differs.

- [ ] **Step 1: Confirm 106 is inert** — `ssh pve3 'pct status 106; pct config 106 | grep -E "onboot|net0"'` → `stopped`, `onboot: 0`. If not stopped, stop and re-check before proceeding.
- [ ] **Step 2: Destroy** — `ssh pve3 'pct destroy 106'`. Nothing is copied out and nothing is backed up (operator, 2026-11-30).
- [ ] **Step 3: Create** — `scripts/fleet/35-create-edge.sh`. Expect the four assertions green.
- [ ] **Step 4: Record the version** — `ssh pve3 'pct exec 106 -- traefik version'`; if it is not `3.6.5`, set `TRAEFIK_VERSION` to what it reports and commit `chore(pins): record the traefik actually installed`.
- [ ] **Step 5: Seed the secret** — write the operator's address into `/root/acme-email` in CT 150, `chmod 600`, and verify `pct exec 150 -- stat -c '%a %n' /root/acme-email` → `600`.
- [ ] **Step 6: Deploy without routers** — `scripts/fleet/40-deploy-edge.sh`.
- [ ] **Step 7: Verify the surface** — `pct exec 106 -- ss -tlnp` lists **only** `:80` and `:443`; `curl -s -o /dev/null -w '%{http_code}\n' http://10.10.10.10:8080/dashboard/` → connection refused; `curl -s http://10.10.10.10/` → `404` from traefik, no service proxied.
- [ ] **Step 8: Commit** any pins change; report the assertions verbatim.

### Task 5: MFA gate (operator) — nothing proceeds without it

- [ ] **Step 1: The operator enrolls TOTP for `jcallen` in authentik and sets MFA required.** Ask; do not continue past this task until they say it is done.
- [ ] **Step 2: Prove it from the inside** — `curl -s http://10.10.10.53:9000/` still 200 (the IdP works), and the operator's own login reaches the TOTP prompt.

### Task 6: Publish `auth.schcal.org`

- [ ] **Step 1: Staging first.** Temporarily set `caServer: https://acme-staging-v02.api.letsencrypt.org/directory` in the deployed config only (`--staging` flag on `40-deploy-edge.sh`, which rewrites that line in the rendered copy), deploy `--with-routers`.
- [ ] **Step 2: Prove HTTP-01 from outside** — `curl -sI http://auth.schcal.org` → `301` to https; `echo | openssl s_client -connect auth.schcal.org:443 -servername auth.schcal.org 2>/dev/null | openssl x509 -noout -issuer -dates` → a **staging** issuer.
- [ ] **Step 3: Flip to production** — deploy `--with-routers` without `--staging`; same `openssl` probe → `Let's Encrypt`; `journalctl -u traefik | grep -i acme` shows no error.
- [ ] **Step 4: Verify from the internet**, not the LAN: `curl -sI https://auth.schcal.org` → 200; `crt.sh` for `schcal.org` → `auth.schcal.org` only; `curl -k https://10.10.10.10/api/overview` → 404.
- [ ] **Step 5: Confirm the gate did its job** — with MFA on, the login page is reachable; no route carries `forwardAuth` (`grep -c forwardAuth configs/traefik/dynamic/*.yml` → 0).

### Task 7: Forward-auth standing by, docs, and the AGENTS.md amendment

- [ ] **Step 1: Create the proxy provider + application in authentik** (UI, or API once a fresh token exists): domain-level forward-auth, external host `*.schcal.org`, embedded outpost `authentik_host=https://auth.schcal.org`. Leave the LDAP outpost's `AUTHENTIK_HOST` on localhost. Verify `/outpost.goauthentik.io/auth/traefik` answers 401/403, not 404.
- [ ] **Step 2: `inventory/hosts.py`** — add a comment under `infra` that `traefik` is **deliberately absent** (no sshd; it is administered by `pct`), replacing the stale `# ("traefik", …)` line.
- [ ] **Step 3: `docs/operations.md`** — a §5 runbook: read the listeners, renew-dry-run on staging, the monthly `apt-get dist-upgrade` + `systemctl restart traefik` action, `acme.json` expiry check, and "destroying 106 loses `acme.json`, not the fleet".
- [ ] **Step 4: `AGENTS.md`** — amend the 100–107 scope note: 106 was destroyed on 2026-11-30 and is now the edge LXC; the others are still out of scope.
- [ ] **Step 5: Full test run** — `make test` (or `python3 -m pytest -q` + the repo's shell tests) → pass; commit `docs(edge): runbook and the 106 amendment`.
