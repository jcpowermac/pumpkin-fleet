# Edge day one: traefik at 10.10.10.10, HTTP-01 certificates, the IdP published

Date: 2026-11-30
Status: **approved and implemented, 2026-11-30.** LXC 106 (`traefik`, `10.10.10.10`) is created and
serving 80/443. **`auth.schcal.org` is published with a production Let's Encrypt certificate**, and
the MFA gate in step 4 of *Rollout* did **not** pass first: the operator chose to publish the IdP
login page behind a single factor rather than wait for TOTP enrollment. That is their call on their
fleet, recorded here because the design made it a hard gate and because the exposure is the kind you
cannot quietly undo (the hostname is in Certificate Transparency logs, and browsers were served a
one-year `strict-transport-security: … includeSubDomains; preload` header on that host). Retract with
`scripts/fleet/40-deploy-edge.sh` (no flags) — it deletes `routers.yml` and stops publishing. Where this document describes the approved design it stays as approved;
where the build turned out differently, the amendment below says so.

## Amendment at implementation (2026-11-30)

Three things here did not survive contact with the build. None of them changed the security shape.

1. **Not installed by community-scripts.** Its confirmation reads from `/dev/tty`, so over ssh it exits
   with `User exited script` and creates nothing; automating around that costs a PTY and a slower, less
   reproducible run. `scripts/fleet/35-create-edge.sh` instead does what that installer produces — an
   unprivileged Debian 13 LXC plus a GitHub-release traefik — and does two things it cannot: **pins the
   version** (the installer always takes `latest`) and **verifies its sha256**. `openssh-server` is
   removed on the way, because `pct exec` is the administration path and a listener nobody uses is only
   something to patch. Every assertion under *Container hardening* is still asserted.
2. **A shell script, not `tasks/edge.py`.** `scripts/fleet/40-deploy-edge.sh` replaced the planned
   pyinfra deploy: the edge is a container managed with `pct`, so a pyinfra fact could not read
   `acme.json`'s mode meaningfully, and three `pct push` calls did not need the machinery. The shape the
   design asked for is unchanged — one command, config only, the ACME address substituted at deploy time,
   `acme.json` never touched. It matches `30-create-proxy.sh`, which is also plain bash.
3. **No `traefik validate`.** Traefik 3.8's CLI has only `version` and `healthcheck`, so the design's
   "validate before you restart" became a real start: the previous config is kept at
   `/etc/traefik/traefik.yml.prev`, and a unit not `active` two seconds after the restart gets it back
   while the script fails — because a config error under `Restart=always` would otherwise loop quietly
   and take everyone's HTTPS with it.
Parent: `2026-11-24-traefik-edge-tls-design.md` — still the reference for the cockpit routes (§4a)
and for the OPanel decision. This document is its first slice and **supersedes it wherever they
disagree** (the two disagreements are in Approaches).

## Intent

One unprivileged LXC holds the fleet's only public HTTPS listener, keeps its Let's Encrypt certificates via
HTTP-01, and serves `auth.schcal.org` → authentik. After this slice, the fleet has an edge that a
later slice adds routes to by adding one A record and one router.

The operator chose this slice on 2026-11-30 and **held OPanel/OIDC** — the panel routes and the
OPanel OIDC wiring from the parent design are explicitly not here, though this slice is what they
were waiting on (an HTTPS issuer with stable hostnames).

## Goals

- An unprivileged LXC 106 `traefik` at `10.10.10.10`, built by `scripts/fleet/35-create-edge.sh` and
  hardened by assertion (see The machine).
- Certificates issued and renewed by traefik itself over HTTP-01, no second ACME client, no DNS
  provider, no DNS token.
- `auth.schcal.org` → `10.10.10.53:9000`, HTTPS from inside and outside the LAN, valid chain.
- authentik's forward-auth provider configured and reachable, so a later route is one middleware
  line — **but no route gated in this slice.**
- The IdP is public, so it is hardened before it is exposed: MFA required, rate limited, headers.
- Everything reproducible: `configs/traefik/` in git, a create script, a deploy task, operations.md.

## Non-goals

- Cockpit routes and the node-side `cockpit.conf` work (parent §4a).
- OPanel routes, OPanel OIDC, per-server admin lists — **held by the operator**.
- Proxmox `:8006`, observability, certmate, backups of `acme.json` beyond a named runbook step.
- A VPN. Zero trust was decided in the parent; this slice does not reopen it.
- **Re-homing authentik.** Asked and answered the same day: it stays in LXC 150 for this slice. It is
  the one service where a VM's kernel boundary genuinely pays (a Django app with a database, an LDAP
  outpost and the fleet's SSH/Cockpit logins behind it), but it is its own project and it waits on
  two things this fleet does not have yet: **a proven `pg_dump` of the IdP database** (plan.md Task 3
  Step 4 is unchecked) and a decision taken **with `docs/ldap-sssd-offline-investigation.md` open** —
  a new LDAPS endpoint is precisely the input that investigation is missing, not something to change
  mid-flight. traefik is the opposite profile and stays in a container: a memory-safe Go binary, no
  database, no user data, config in git, rebuildable in five minutes.

## Anti-goals

- `auth.schcal.org` reachable from the WAN with a password-only admin login.
- traefik's dashboard or API reachable by anyone.
- The fleet's private keys on any machine other than the edge.
- Two ACME clients racing over one certificate.
- More hostnames published than are actually routed. HTTP-01 rules out a wildcard, so every
  hostname we serve is a line in Certificate Transparency; the residual practice that replaces the
  wildcard's protection is: **no A record and no router until a name is really being published.**
  (`auth.schcal.org` and `lobby.schcal.org` are already public A records, so day one adds nothing
  that is not already searchable.)

## Constraints (as of today, not as of the parent design)

- **NAT is live**: the operator forwards **both `80` and `443` → `10.10.10.10`** (2026-11-30), and
  `24587 → Velocity`. 80 stays public permanently — it is how the certificates renew.
- **LXC 106 may be destroyed** (operator, 2026-11-30), so the parent design's plan stands: destroy
  the legacy traefik container and **reuse VMID 106**. AGENTS.md's "do not touch 100–107" needs a
  one-line amendment recording that 106 was destroyed deliberately for the edge; that edit ships
  with this slice. Nothing in `101`–`105`, `107` changes.
- **No DNS provider, no token.** HTTP-01 replaces the whole DNS-01 branch of the parent design:
  no DuckDNS account, no `_acme-challenge` CNAME in Squarespace, no keepalive timer, no secret on
  CT 150 for the edge.
- Only `201` (lobby) and `205` (velocity) exist. `202`–`204` are unbuilt, which is a second reason
  the cockpit routes do not belong in this slice.
- Public DNS already has `auth`, `lobby`, `www`, `mx`, `a.velocity` → `98.250.15.60`. **No new A
  record is needed for day one.**
- `pins.env` has `IP_TRAEFIK` but no `VMID_TRAEFIK`. The ACME account address must not be committed
  either: the fleet already keeps such values as 0600 files in CT 150 and fetches them at deploy
  time, so that is where it goes (see Blocked on the operator);
  `inventory/hosts.py` has `traefik` commented out.
- The community-scripts installer fetches traefik's **latest** GitHub release into `/usr/bin` and
  its updater always replaces it with latest. Nothing in that path pins a version, and the fleet's
  rule is that no version moves on its own — so the pin has to be ours (see Approaches 3).
- `tests/test_docs.py` fails if a script exists that `docs/operations.md` does not name.

## Approaches

The parent design settled the shape (a uCore VM running traefik in podman, DNS-01 wildcard,
forward-auth). Three of its inputs have since changed — the challenge, the base image, and the
operator's instruction to use the community-scripts container.

**1. What the edge box is.** The security question the operator asked, answered here rather than
buried: an **unprivileged LXC shares pve3's kernel**, so a kernel privilege-escape from inside it is
root on the host — and pve3 holds every world zvol and the authentik container. That is the one
protection a VM buys, and it is not the fleet's existing security model: **authentik, the
highest-value service in the fleet, is already an unprivileged community-scripts LXC on that same
kernel.** A VM edge would protect the host from a kernel bug while the IdP sits in the same
position. So the honest trade is: LXC = less to build and one fewer path to patch; VM = one more
kernel boundary, in a fleet that does not otherwise rely on kernel boundaries.
- **Unprivileged LXC 106 from `community-scripts.org/scripts/traefik` (chosen)**, with the four
  assertions in The machine and the patch cadence below. This is also what the box being destroyed
  was, so it is the same shape replaced by a known-good one.
- *A uCore VM, the parent design's choice.* Kept as the fallback if the assertions below cannot be
  met. Rejected now on the reasoning above, and because it means a qcow2 import, a two-stage rebase
  and an ignition render to run one Go binary.
- *Add `traefik` to `20-create-nodes.sh`'s NODES list.* Still out: that script destroys and
  recreates freely, which is exactly wrong for a box holding `acme.json`.

**2. How the certificates are issued.** (This replaces the parent design's DNS-01 decision, once
the operator opened 80 and declined a DNS provider.)
- *DNS-01 wildcard* (the parent design): one cert, and it hides service names from CT logs. Rejected
  — it needs a DNS API, i.e. a DuckDNS token or moving the zone, and the operator declined both.
- *TLS-ALPN-01*, which needs only 443: rejected as moot now that 80 is forwarded, and it is the more
  brittle challenge — a hiccup on 443 breaks the service and its own renewal at once.
- **HTTP-01 on the `web` entrypoint. Chosen:** the most-tested path, needing nothing but the port the
  operator already opened. Cost: **no wildcard** → one certificate per router, and every served
  hostname appears in CT logs.

**3. How the traefik version is pinned.** The installer always takes GitHub `latest`, so a pin has
to live outside it.
- **`pins.env` records `TRAEFIK_VERSION` as the version actually installed, and an upgrade is a
  deliberate act**: download a named release tarball to `/usr/bin`, restart, and bump the pin.
  **Chosen** — it matches how `OS_IMAGE`/`OS_TAG` already work and it costs nothing to write down.
- *The script's own updater button*: rejected for routine use. It is a fine emergency path and an
  unreviewed version bump otherwise.

## Design

### The machine

LXC **106** (the legacy container of that ID is destroyed first), name `traefik`, Debian 13, static
`10.10.10.10/24` on `vmbr1`, `onboot=1`, the installer's defaults for size (1 vCPU / 512 MB / 2 GB —
more than a reverse proxy uses). Created by `scripts/fleet/35-create-edge.sh`, a thin wrapper that
refuses if 106 already exists, creates the container and installs a pinned, sha256-verified traefik, and
then **asserts the four things that make this container safe to put on the internet**:

1. `unprivileged: 1` — the installer's default, asserted rather than assumed.
2. `features:` carries **no `nesting`** — set to `0` explicitly instead of inheriting whatever the
   installer chose. A proxy never needs it, and it is the isolation knob that matters most here.
3. **No host bind mounts** — no `mp0:` in the config: nothing of pve3's filesystem crosses in.
4. **Only 80 and 443 listen.** The installer's own success line prints `http://<ip>:8080`, i.e. its
   default config has a dashboard listener; our static config has no `api`, no `dashboard` and no
   third entrypoint, so there is nothing to firewall — 80 and 443 are public by NAT, and that is the
   whole surface.

Management is `pct exec 106 --` from pve3, exactly like authentik: **no cockpit, no sssd, no SSH
key**, which also means the box that fronts the IdP never depends on the IdP to be administered,
and a container with a dead network is still reachable.

**Patch cadence** (the risk LXC-vs-VM does not change): a Debian container on the public internet
with nobody running `apt upgrade` is the real exposure, not the isolation model. The runbook gets a
named monthly action — `apt-get update && apt-get dist-upgrade` + `systemctl restart traefik` (and
`pct reboot 106` after a kernel/host-shared change), plus the deliberate traefik upgrade from
Approaches 3 — and the LE expiry e-mail as an external canary that this box is being looked at.

### traefik

The installer's native binary at `/usr/bin/traefik` under `traefik.service` — no container inside
the container, which keeps the nesting assertion above honest.

Config lives at the paths the installer already uses: `/etc/traefik/traefik.yml` (static), a file
provider directory watched by traefik (`/etc/traefik/dynamic/`, `watch: true`), and
`/etc/traefik/acme.json` (0600, created on first successful issue and **never overwritten by a
deploy**). Everything in `/etc/traefik` except `acme.json` is owned by git: the deploy replaces it
wholesale, so a rebuilt 106 is a `pct destroy` plus the create script plus one deploy script run.

Static config: entrypoints `web :80` and `websecure :443`; `certificatesResolvers.le.acme` with
`email` from `pins.env`, `storage: /etc/traefik/acme.json`, and
`acme.httpChallenge.entryPoint: web`; **no `api`, no `dashboard`, no `ping`**. Port 80 is a challenge
responder and a redirect and nothing else — **no router is attached to `web`**, so nothing is served
over plain HTTP.

HTTP-01 cannot issue a wildcard, so there is no default certificate: **each router names its own
resolver** (`tls: {certResolver: le}`), and traefik holds one certificate per router host set,
issued and renewed independently.

Dynamic config, in git at `configs/traefik/dynamic/`:

```yaml
http:
  routers:
    authentik:
      rule: Host(`auth.schcal.org`)
      entryPoints: [websecure]
      service: authentik
      tls: {certResolver: le}
      middlewares: [security, auth-ratelimit]
  services:
    authentik: {loadBalancer: {servers: [{url: "http://10.10.10.53:9000"}]}}
  middlewares:
    security: {headers: {sslRedirect: true, stsSeconds: 31536000, ...}}
    auth-ratelimit: {rateLimit: {average: 10, burst: 30, period: 1s}}
```

Nothing gets a `forwardAuth` middleware in this slice. The `web` entrypoint redirects
(`to: websecure, scheme: https`) and answers `/.well-known/acme-challenge/*`, which traefik serves
ahead of that redirect.

Deployed by `scripts/fleet/40-deploy-edge.sh`: static config, dynamic config, then a restart that is
verified and rolled back if the unit does not come up (the unit itself is written by the create script).

### DNS and the certificate

**No DNS changes for day one:** `auth.schcal.org` already resolves to `98.250.15.60`, which is where
traefik answers. Every router that goes live later adds exactly one public A record and one router —
and accepting that its name enters CT at that moment is the price of HTTP-01.

Inbound 80 is now part of the availability contract: **if it breaks, renewal fails 60 days later,
not immediately.** So the runbook gets one cheap check instead of a monitoring stack — read
`acme.json`'s expiry after each renewal window — and the LE expiry notice goes to a real mailbox via
the account email in `pins.env`.

### authentik (now internet-facing)

**Hard gate: MFA before the route.** A certificate is not a login page: traefik can hold a valid
certificate for `auth.schcal.org` while no router serves it, so the box, the redirect and the
challenge can all be proven first. The router that answers authentik's UI is added **only after**
`jcallen` has TOTP enrolled and MFA is required — there must be no password-only path to a public
IdP, not even for a few hours.

Then, in this order: embedded proxy outpost `authentik_host: https://auth.schcal.org` (the URL
browsers are redirected to; the *LDAP* outpost's `AUTHENTIK_HOST` is outpost→core traffic and stays
on localhost), proxy provider `fleet-forward-auth` in domain-level forward-auth mode with external
host `*.schcal.org`, matching application, and a check that
`/outpost.goauthentik.io/auth/traefik` answers. No router uses it yet.

### Rollout order

0. `pct destroy 106` — the legacy traefik LXC (stopped, `onboot=0`) frees the ID. Nothing is copied
   out of it and nothing is backed up, per the operator's call on 2026-11-30.
1. `35-create-edge.sh` → LXC 106, static `10.10.10.10`, `onboot=1`; the script ends by printing the
   four assertions and failing if any is wrong. Reachability is `pct exec 106 --`.
2. `40-deploy-edge.sh`: replace `/etc/traefik`, start with no routers; confirm
   `traefik.service` is active and `ss -tlnp` inside 106 shows **only** 80 and 443.
3. Point the resolver at **LE staging** and prove HTTP-01 from outside: `curl -sI
   http://auth.schcal.org` → 301, `openssl s_client -servername auth.schcal.org` → a staging chain.
   Then flip to production and re-issue.
4. **MFA enrolled and required.** Then add the `authentik` router. Verify from outside the LAN.
5. Outpost provider/application, headers, rate limit. Confirm no route is gated (auth answers 200,
   no redirect loop).
6. `inventory/hosts.py` uncomment, pins.env entries, `docs/operations.md` (script + runbook, for
   `test_docs.py`), commit.

### Verification (all must pass)

- `curl -sI https://auth.schcal.org` from a non-LAN client → 200, chain valid to LE root.
- Same from a LAN client → same cert (LAN path confirmed; if hairpin fails, add Omada LAN DNS
  entries — a rollout detail, not a design dependency).
- `curl -sI http://auth.schcal.org` → 301 to https, and **nothing ever answers over plain 80**
  (`curl -s http://10.10.10.10/` must not proxy any service).
- `crt.sh` for `schcal.org` → exactly `auth.schcal.org`, nothing else.
- `curl -k https://10.10.10.10/api/overview` and `/dashboard/` → 404, and `curl -s http://
  10.10.10.10:8080/dashboard/` fails to connect (the installer's default listener is gone).
- `pct config 106` → `unprivileged: 1`, no `nesting`, no `mp0:`; `pct exec 106 -- ss -tlnp` shows
  only 80 and 443; `traefik version` equals `TRAEFIK_VERSION` in `pins.env`.
- Staging-resolver dry run renews, and `acme.json` is reloaded without a restart (file watch).
- `auth.schcal.org` with MFA not yet enrolled → the login refuses; with it → 200.
- A second `35-create-edge.sh` run against a live 106 refuses to destroy it.

## Calls I made (correctable)

LXC over VM for the edge, on the reasoning in Approaches 1 (the fleet already runs authentik as an
unprivileged LXC on the same kernel, so the kernel boundary was never the model) and with the four
assertions as the price · reuse ID 106 after destroying the legacy container (the operator has no
objection and no backups, and there is no security argument for keeping a stopped container whose
disk holds an unused private key) · HTTP-01 over TLS-ALPN-01 · version pinned by recording what got
installed and upgrading deliberately, rather than using the installer's updater · a thin
`35-create-edge.sh` wrapper so creation is reproducible and refuses to clobber a live box ·
management by `pct exec` rather than cockpit/sssd · LAN path verified during rollout with LAN DNS as
the fallback · dashboard/API off entirely · MFA-before-route as a hard gate, its exact authentik
mechanism left to the builder · HSTS/rate-limit values are starting points, not policy · patch
cadence and `acme.json` expiry are runbook actions, not monitoring.

## Blocked on the operator

Nothing gates the start.

**The ACME account address is not stored in this repo** (operator, 2026-11-30). It follows the fleet's
existing secret pattern instead of `pins.env`: a single line in `/root/acme-email` in CT 150 (0600,
beside `/root/authentik-api-token` and `/root/ldap-user-password`), read at deploy time and rendered
into `/etc/traefik/traefik.yml` on 106 — the same fetch `20-create-nodes.sh` already does for the sssd
bind credential. Let's Encrypt sends expiry and account notices to that address, so it is also the
external canary that the edge has been looked at. Still theirs, mid-rollout: enrolling TOTP and
setting MFA required on their authentik user (step 4). The
authentik API token in CT 150 is expired, so if the plan drives authentik over the API rather than
the UI, a fresh token is needed too.
