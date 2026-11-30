# LDAP logins intermittently refused on a fresh node (sssd goes offline) — OPEN

Investigated 2026-11-30 on `lobby` (VM 201, `10.10.10.54`), the only game node standing after the
fleet was destroyed and rebuilt that day. Status: **the denial is understood; the trigger that
closes sssd's pooled LDAPS connection is not yet attributed.** No fix has been applied. `lobby`
and CT 150 carry no config change from this investigation.

Related: `docs/ldap-handoff.md` §11–§12 (how LDAP+sssd+cockpit was made to work on the old
nodes), `docs/spike-notes.md` §26 (proving things on the node, not the laptop).

## 1. The symptom, as reported

Cockpit login as `jcallen` on `lobby` fails. Nothing else about the node looks wrong: the server,
the proxy, Podman, the panel are all healthy, and `getent passwd jcallen` works.

## 2. What actually refused the login

`journalctl` on lobby, 2026-11-30 20:18:02 UTC (the operator's attempt — cockpit reaches PAM
through its usual local ssh hop, `rhost=127.0.0.1`):

```
sshd-session[16796]: pam_sss(sshd:auth): authentication failure; ... rhost=127.0.0.1 user=jcallen
sshd-session[16796]: pam_sss(sshd:auth): received for user jcallen: 6 (Permission denied)
sshd-session[16796]: Failed password for jcallen from 127.0.0.1 port 44952 ssh2
```

The reason sssd gave, from `/var/log/sssd/sssd_pam.log`, same second:

```
[pam] [cache_req_common_process_dp_reply] (0x3f7c0): [CID#73] CR #277:
       Could not get account info [1432158212]: SSSD is offline
```

**So the login was refused by sssd, on the node, because sssd believed the domain was offline.**
authentik never refused this user; no LDAP bind was even attempted for the user's credential.

The same log, from the backend, shows why it thinks it's offline — `/var/log/sssd/sssd_ldap.goauthentik.io.log`:

```
20:12:21 [be[ldap.goauthentik.io]] [sdap_dom_enum_ex_users_done] Can't contact LDAP server
20:23:02 [be[ldap.goauthentik.io]] [sdap_dom_enum_ex_users_done] Can't contact LDAP server
```

Four occurrences in total, every one attached to `sdap_dom_enum_ex_users_done` — sssd's periodic
`enumerate = true` sweep. OpenLDAP reports a dead pooled socket as `Can't contact LDAP server`;
sssd responds by taking the domain offline, and PAM requests that land in that window are denied.
On a fresh node there is nothing cached to fall back on (§5).

## 3. Ruled out — each with the measurement that rules it out

| Theory | Evidence against it |
|---|---|
| **Network between node and authentik.** Both are VMs on the **same bridge on the same physical host (pve3)** — there is no switch, no gateway, no NAT in the path. pve3: `nf_conntrack_count` **0** of 262144, `nf_conntrack: table full` **0** times, `tcp_timeout_established` 432000 s. | Not a network event, physically. |
| **authentik LDAP outpost down / restarting.** `systemctl show authentik-ldap`: `NRestarts=0`, `ExecMainStartTimestamp=Mon 2026-11-23 08:28:45 EST` — up a week. In the same minute the login was refused, it logged `Bind request` → `"event":"User has access"` for `bindDN=cn=jcallen,…` from `client=10.10.10.54`. | The server was serving that node, successfully, concurrently. |
| **authentik's LDAP responses are too slow for sssd's timeouts.** Slowest `took-ms` in the outpost's own log over 6 h: **2259 ms** (binds cluster around 1150–1250 ms). sssd's `ldap_network_timeout` / `ldap_opt_timeout` default to 6–10 s. | Nothing came close to a timeout. |
| **The outpost kills idle connections** (my first theory, and wrong). Measured directly: an idle TLS/LDAPS connection from lobby to `10.10.10.53:6636`, held open with `select()` — still `ESTAB` after **12.5 minutes**, no TLS alert, no EOF. | No idle teardown at ≥12 min. |
| **The outpost's `Could not disconnect session, connection not found` warnings are the trigger.** They are routine: **288** `session end event` lines in 3 h (≈1 per 37 s), and `initialized direct binder` fires on a fixed 5-minute cycle (18 times in 90 min). | Constant background noise, not correlated with the failures. |
| **sssd is not wired into PAM.** `authselect current` → `Profile ID: sssd`; `pam_sss` appears 4× in both `/etc/pam.d/system-auth` and `/etc/pam.d/password-auth`. | Wired. (My first check said otherwise and was wrong: a **non-sudo** `grep` on `/etc` returns nothing and reads as "line absent" — the `AGENTS.md` gotcha, and I walked straight into it.) |
| **Cockpit, not LDAP.** `cockpit.service` `active (running)`, `cockpit-tls` on `*:9090`, `cockpit` in the firewalld zone, laptop `GET https://10.10.10.54:9090/` → **200**. And PAM *was* reached, which only happens after cockpit's ssh hop. | Cockpit's part of the chain works. |
| **Missing home dir or a directory that has no primary group** (§12's two old causes). `/home/jcallen` exists (`jcallen fleet-admins 0750`), `getent passwd jcallen` → uid 2007 **gid 29163**, and `fleet-admins` exists in LDAP. | Not those. |
| **SELinux blocking the LDAP port.** `semanage port -l` → `ldap_port_t tcp 6636, …`. | Labelled (the template does this). |

## 4. Why this never bit on the old fleet

`sssd.conf` carries `cache_credentials = true` (and `offline_credentials_expiration = 60`). The
old nodes had a cached credential from earlier successful logins, so an offline window was covered
by the cache. A **rebuilt node has an empty cache**, so the first login that races an offline
window is simply refused. That is the "deploy a new machine end-to-end and it WORK" gap: the
working configuration was quietly depending on state only an *old* node has.

## 5. Still open — who closes the pooled connection

`sdap_process_result` says the socket is dead, but not who killed it. Two candidates remain:
sssd expiring/recycling its own pooled connection mid-flight, or the outpost ending that session.
The evidence is unrecoverable from what's on disk: `/var/log/sssd/sssd_ldap.goauthentik.io.log`
sits at ~1 MB with verbose `(0x0400)` lines and had already rotated past two of the four failures,
and neither node's current log holds any new occurrence to correlate against the outpost's clock.

To close it: set `debug_level = 6` and `ldap_opt_debug = true` in the domain section for about an
hour of passive watching (it recurs roughly twice an hour, and needs no login and no password), and
correlate sssd's OpenLDAP detail with the outpost's session logs.

One related measurement that raises the cost either way — the connection sssd holds to the outpost:

```
ESTAB 0 0 10.10.10.54:34758 10.10.10.53:6636 users:(("sssd_be",pid=1241,fd=18)) timer:(keepalive,117min,0)
```

TCP keepalive with a ~2 h idle probe: sssd will happily hold a dead socket for two hours.

## 6. Fixes under consideration — none applied

1. **Recycle before it dies** (`templates/fleet.ign.butane`, sssd domain): `ldap_idle_timeout`,
   `ldap_connection_expire_timeout` + `ldap_connection_expire_offset`, so a pooled connection is
   replaced well inside the sweep interval and a dead one is never reused. `offline_timeout = 5` so
   a blip costs 5 s instead of the default ~30 s. Trade-off: more binds against a server whose binds
   already cost ~1.2 s.
2. **Provisioning must not lie.** Every LDAP step in the template's post-rebase branch ends in
   `2>/dev/null || true`, so a node reports success with a half-provisioned domain. Drop it, and
   have `tasks/gameserver.py` fail unless the domain is Online and `getent passwd <bind user>`
   resolves from a flushed cache.
3. **Put LDAP in the existing verify timer.** `fleet-verify.timer` already runs every ~20 min
   (plugins only). Add: `sssctl domain-status` is Online, and a real bind as the bind DN
   (`ldapwhoami` with the credential already on the node — no human password needed). Turns "the
   operator notices" into a signal.
4. **`enumerate = true`** is what creates the long-idle pooled connection this rides on — but §11.2
   of `docs/ldap-handoff.md` put it there deliberately to stop ghost group members, so it stays
   until proven otherwise.

## 7. Separate gaps found while investigating (same "new machine" theme)

- `authselect current` reports `Enabled features: None` and `oddjobd` is `disabled`, so
  **`pam_mkhomedir` is unwired**: lobby has a home directory only because the template hardcodes
  `install -d -o 2007 -g 29163 -m 0750 /home/jcallen`. Any second authentik user cannot log in —
  exactly §12's "no home dir" failure, still latent.
- The template's blanket `|| true` (§6.2) is a general provisioning problem, not an LDAP one.

## 8. Commands that reproduce the evidence

```sh
# The denial and its cause, on the node:
sudo journalctl --since "2026-11-30 20:17" --until "2026-11-30 20:19" | grep -E "pam_sss|jcallen"
sudo grep -h "Could not get account info" /var/log/sssd/sssd_pam.log | tail
sudo grep -h "Can't contact" /var/log/sssd/sssd_ldap*.log

# The server was healthy, from CT 150 (note: the CT logs in EST, the nodes in UTC):
journalctl -u authentik-ldap --since "-6 hours" | grep -aoE '"took-ms":[0-9]+' | sort -rn | head -3
systemctl show authentik-ldap -p NRestarts -p ExecMainStartTimestamp

# Does the outpost kill idle connections? (it does not, as measured)
python3 - <<'PY'
import ssl, socket, select, time
ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
t0 = time.time()
s = ctx.wrap_socket(socket.create_connection(("10.10.10.53", 6636), 10), server_hostname="10.10.10.53")
s.settimeout(None)
print("connected", flush=True)
while time.time() - t0 < 900:
    if select.select([s], [], [], 15)[0]:
        if not s.recv(16):
            print(f"closed by server after {int(time.time()-t0)}s", flush=True); break
print("still alive", flush=True)
PY
```

## 9. Upstream research (2026-11-30)

Versions under test: **sssd `2.13.2-2.fc45`** on lobby (`sssd-client-2.13.2-2.fc45.x86_64`, built
from upstream 2.13.2 by packit 2026-11-06) and **authentik `2026.8.6`** running the LDAP outpost as
a **binary** (`/opt/authentik/bin/ldap`, unit `authentik-ldap.service`), not the container image.

### The matching issue is in sssd, not authentik

**[SSSD/sssd#9317](https://github.com/SSSD/sssd/issues/9317)** — *LDAP/StartTLS: transient TLS
handshake failure on an expiring connection marks the backend offline instead of reconnecting*
(closed 2026-11-05). Its report describes our symptom as precisely as if it were written from our
journal:

> "logins and directory lookups occasionally fail for several seconds even though the LDAP server is
> reachable the whole time … It happens when a login or lookup arrives at almost exactly the moment
> SSSD is replacing its cached LDAP connection … Instead of discarding that socket and reconnecting,
> SSSD logs an error and **marks the whole backend offline**, so every user request fails during the
> offline window. **Raising `ldap_connection_expire_timeout` makes it rarer … but does not eliminate
> it.**"

Fix: [PR#9577 *ldap: retry TLS handshake on timeout*](https://github.com/SSSD/sssd/pull/9577)
(merged 2026-11-05), backported as
[#9609](https://github.com/SSSD/sssd/pull/9609) to `sssd-2-13`, and **released in
[2.13.2](https://github.com/SSSD/sssd/releases/tag/2.13.2) on 2026-11-06** — which is the version
this node already runs.

**So the fix is installed and the symptom still happened on 2026-11-30.** That matters: #9317 is the
same *failure mode* (a transient connection error takes the whole backend offline) but a different
*code path*. Theirs is the failure to **start** TLS (`Could not start TLS encryption`, StartTLS).
Ours is an already-established **LDAPS** connection found dead while reading a result —
`sdap_process_result` / `Can't contact LDAP server` — so #9577's retry never applies. Same family,
unpatched path.

Adjacent, still-open sssd issues in that family:

| Issue | State | Why it matters here |
|---|---|---|
| [#7045 Provider sporadically considered Offline and never restores](https://github.com/SSSD/sssd/issues/7045) | **open**, 46 comments, last activity 2025-05-29 | Same shape (backend flips offline, users must wait or restart sssd) across 2.6.3–2.9.5 and multiple distros; no upstream resolution. |
| [#4017 sdap code can mark the whole sssd_be offline](https://github.com/SSSD/sssd/issues/4017) | closed 2020 | The design complaint behind all of this: one request's connection error takes down the whole domain rather than that request. |
| [#9317 (above)](https://github.com/SSSD/sssd/issues/9317) | closed 2026-11-05 | Fixed for the TLS-start path only; the reporter's own conclusion is that tuning `ldap_connection_expire_timeout` is mitigation, not cure. |

The practical reading: **do not wait for upstream.** The offline window has to be made small on our
side, and the node has to be able to prove the login path works.

### authentik: nothing matches "the outpost drops the client's connection"

Searched the tracker for the outpost closing/dropping client connections, LDAPS+sssd combinations,
and for the outpost's own warning strings. **No issue describes the outpost killing an established
client connection** — which matches what was measured here (§3: an idle LDAPS connection to the
outpost lived ≥12.5 min). The authentik issues that *do* exist are about the outpost being slow and
about how it caches, both of which fit the ~1.2 s binds and the ~1 session-end event every 37 s:

| Issue | State | Relevance |
|---|---|---|
| [#26036 providers/ldap: support fetching users/groups on-demand instead of caching the entire tree](https://github.com/goauthentik/authentik/issues/26036) | **open** | The outpost holds/caches the whole user+group tree; the cost of binds and enumeration sweeps rides on that. |
| [#27400 [LDAP Outpost] Cached mode — inconsistent membership results and severe performance…](https://github.com/goauthentik/authentik/issues/27400) | closed 2026-11-04 | Membership weirdness + performance in cached mode; adjacent to §11.2's ghost-member history in `docs/ldap-handoff.md`. |
| [#9955 Increase LDAP provider performance](https://github.com/goauthentik/authentik/issues/9955) | closed | Slow binds are known and complained about for years. |
| [#15465 outposts: use sqlite or postgres for sessions](https://github.com/goauthentik/authentik/issues/15465) | closed | The in-memory session bookkeeping that emits `Could not disconnect session, connection not found`. |
| [#26463 Outpost reconnect backoff never resets after a healthy WebSocket session](https://github.com/goauthentik/authentik/issues/26463) | **open**, 2026-11 | Outpost lifecycle fragility in 2026.x; different transport (outpost↔server), not client-facing. |

So: the honest answer to "isn't there an authentik issue?" is **no matching one** — the matching one
is sssd's #9317, and authentik's contribution here is latency and cache design, not connection
handling.

### What this changes about the plan

1. §6.1 (`ldap_idle_timeout` / `ldap_connection_expire_timeout` / `offline_timeout = 5`) stays,
   but is now understood as **mitigation only** — sssd's own maintainer and reporter agree tuning
   "makes it rarer but does not eliminate it". §6.2 and §6.3 (provisioning must fail loudly, verify
   must assert the login path) are what actually protect a rebuilt node.
2. We have a **reportable upstream case** with unusual evidence quality: same-host L2 (so no network
   hand-wave), healthy server with concurrent successful binds, LDAPS, `sdap_process_result` path,
   `timer:(keepalive,117min,0)`, and a version where #9577 is already present. Worth filing against
   sssd once §5's `debug_level = 6` + `ldap_opt_debug = true` capture pins the exact OpenLDAP error.

## 10. Investigation status and next actions

- [x] Denial root cause (`ERR_OFFLINE` from the backend, not an authentik refusal).
- [x] Ruled out network / server-down / slow responses / idle teardown / PAM wiring / cockpit.
- [x] Upstream map: sssd #9317 (fixed in the version we run, different path), sssd #7045 open,
      authentik: no matching connection-handling issue.
- [ ] Capture one occurrence with `debug_level = 6` + `ldap_opt_debug = true` to attribute the
      socket close and get OpenLDAP's own error text (~1 h passive; recurs ~2×/h; needs no password).
- [ ] Check upstream `master` for whether the result-reading path (`sdap_process_result`) gained the
      same retry that #9577 gave the TLS-start path; if not, file the report above.
- [x] Try the cheap config knobs first and measure them (§11) — applied on lobby only.
- [ ] Decide on §6.1–6.4 and apply via `templates/fleet.ign.butane` + `tasks/gameserver.py`, with
      tests, so the next rebuilt node cannot come up with a silently broken domain.

## 11. Tried first: the cheap knobs, measured (2026-11-30, lobby only)

Applied on the canary as a **drop-in**, because sssd reads `/etc/sssd/conf.d/*.conf` and this leaves
the file the Ignition template owns untouched (`sssctl config-check` reports
`Used configuration snippet files: 1`):

```
# /etc/sssd/conf.d/fleet-ldap.conf   (mode 0600, root)
[domain/ldap.goauthentik.io]
ldap_offline_timeout = 5
offline_timeout = 5
ldap_connection_idle_timeout = 60
ldap_connection_expire_offset = 120
```

Why these four: `ldap_connection_idle_timeout` (default **900**) makes sssd release a cached
connection once it has been idle that long — recycle it before anything else can kill it, which is
the failure we actually see; `ldap_connection_expire_offset` (default **0**) spreads the 900 s
expiry so nodes don't reconnect in lockstep (the reason upstream has a "randomize it" request); the
two offline timeouts shrink the denial window. **None of these appear in the man page** — the names
and defaults came from the 2.13 source (`src/providers/ldap/ldap_opts.c`, the idle timer lives in
`sdap_id_op.c`), and `config-check` accepts them.

**Method, and a trap worth recording.** Inject a fault with nftables (`reject` on both new and
established traffic to 10.10.10.53:6636 in the node's output chain), force one live LDAP round trip
with `sss_cache -u jcallen; getent passwd jcallen`, then remove the rule and poll. The first run was
garbage: **line 3 of `sssctl domain-status` output is "Active servers…"**, not the status — parse
`^Online status:` or you will report confident nonsense (that run claimed 20 s to offline / 253 s to
recover; both were just loop timeouts). The domain did in fact go offline **1 s** after a live lookup
hit a dead socket.

| case | fault cleared → `Online status: Online` |
|---|---|
| default config | **62 s** |
| drop-in above | 18 s, 23 s, 32 s, 9 s — variable |
| default, NSS traffic every 2 s | 18 s — *user activity does not speed recovery* |
| `sssctl online` | not a subcommand in sssd 2.13; there is no "come back now" lever short of restarting sssd |

This is a **synthetic** version of the bug: here I killed the socket on purpose, so it measures
recovery, not the trigger.

### So does "just log in twice" work?

**Not back to back.** While the domain is offline sssd does not contact the server at all — that is
what offline mode means — so a second attempt is refused identically (`6 (Permission denied)`), and
on a rebuilt node `cache_credentials` cannot rescue it because the cache is empty. Practically:

- today, the rule is **wait ~30 s, then retry** (it was ~60 s before the drop-in);
- a retry inside the window just burns another round trip and looks like "the password is wrong";
- on the old nodes this was invisible, because their cached credentials served the login during the
  same window — which is precisely why a rebuilt node is the first thing to expose it.

### What this did and did not buy

Roughly 2–3× off the outage, and possibly fewer dead-socket reuses once the idle recycle has been
running long enough to judge. It is **not** a fix: the denial window is still nonzero, and the
idle timer was only proven to cover the id-connection cache, not necessarily the long-lived
*enumeration* connection that was implicated in §3 — at `debug_level = 6` the lines
`idle timeout is 60` and `Connection has reached idle timeout, releasing it` will show which is
which. Prevention (§5's capture, then a real answer to who kills the socket) is still the work.

Revert on lobby: `sudo rm /etc/sssd/conf.d/fleet-ldap.conf && sudo systemctl restart sssd`.
After the change, lobby is healthy: domain `Online`, `getent passwd jcallen` → `2007:29163`,
backend answers on `25565`, panel `200` on `3000`, proxy answers on `24587`, no leftover nftables
state, and no change to CT 150 or the template.

