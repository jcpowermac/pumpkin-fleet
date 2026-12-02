# uCore VM spike notes

Task 1 of `docs/plan.md`. **Status: PASS** (2026-11-22).

Everything below was learned the hard way; each item has a symptom so it is recognisable next time.

---

## Current state (as built)

| VMID | Name | IP | Notes |
|---|---|---|---|
| 190 | `ucore-golden` | — | PVE **template**. Reference image only — **do not clone it**, see §5 |
| 201 | `lobby` | 10.10.10.54 | uCore, Cockpit :9090, QGA |
| 202 | `plugins` | 10.10.10.55 | uCore, Cockpit :9090, QGA |
| 203 | `vanilla` | 10.10.10.56 | uCore, Cockpit :9090, QGA |
| 204 | `neoforge` | 10.10.10.57 | uCore, Cockpit :9090, QGA |
| 205 | `velocity` | 10.10.10.52 | uCore, the fleet proxy — **no `scsi1`**, and 2 cores not 4 |

- Base image: FCOS `45.20261030.3.1`, artifact `proxmoxve` / `qcow2.xz`
  (sha256 `afb24063a5464ce6b7edd7ac84440b408e40699886fbff9f01d2b8582a9f2dba`).
- uCore target: `ostree-unverified-registry:ghcr.io/ublue-os/ucore:stable-20261122`
  (digest `sha256:b4f1969034401d4e95a0573c105ea745433db6357b8dfc33d5188f8389367706`).
- Shape: 4 cores / 4096 MB / 40 GiB on `pool`, virtio-net on `vmbr1`, `virtio-scsi-pci`, SeaBIOS.
  VM 205 (`velocity`, `scripts/fleet/30-create-proxy.sh`, pins `PROXY_CORES/MEM_MB/DISK_GB`) is
  **2 cores / 4096 MB** and the only VM with **no `scsi1`**: a proxy holds no world, so
  `pool/mcdata/velocity` would protect four files that `tasks/proxy.py` regenerates — and its
  quadlet unit would then carry the game nodes' `ConditionPathIsMountPoint` guard, which with
  nothing ever mounted there skips the proxy at every boot (`require_data_mount=False`).
  `30-create-proxy.sh` therefore never destroys 205, unlike `20-create-nodes.sh`: on this VM the
  config and the fleet's one forwarding secret sit on the OS disk itself.
- Rebase time: ~5–6 min per node with 4 pulls in parallel from ghcr.io.

**Open discrepancy:** the plan specifies **6144 MB for `neoforge`** (4 GiB heap + JVM overhead).
All four nodes were built at 4096 MB. `qm set 204 --memory 6144` + power cycle still to do.

---

## 1. The working recipe (authoritative)

Source: <https://docs.fedoraproject.org/en-US/fedora-coreos/provisioning-proxmoxve/>

```bash
# storage for snippets + images — `content` is the property name
mkdir -p /var/coreos/snippets /var/coreos/images
pvesm add dir fleet --path /var/coreos --content images,snippets

# ignition goes in the snippets dir
install -m0644 ignition.ign /var/coreos/snippets/<node>.ign

qm create <vmid> --name <node> --cores 4 --memory 4096 --cpu host \
  --net0 virtio,bridge=vmbr1 --scsihw virtio-scsi-pci \
  --agent enabled=1 --tablet 1 --vga serial0 --serial0 socket
qm set   <vmid> --scsi0 "pool:0,import-from=/var/coreos/images/fcos.qcow2"
qm resize <vmid> scsi0 40G
qm set   <vmid> --ide2 pool:cloudinit          # the cidata drive Ignition reads
qm set   <vmid> --boot order=scsi0
qm set   <vmid> --cicustom vendor=fleet:snippets/<node>.ign
qm set   <vmid> --ciupgrade 0
qm set   <vmid> --ipconfig0 ip=<ip>/24,gw=10.10.10.1
qm start <vmid>
```

Implementation: `scripts/fleet/20-create-nodes.sh` (nodes), `scripts/spike/30-create-vm.sh` (spike).

---

## 2. Ignition delivery (the big one)

**Symptom:** `Ignition: no config provided by user`, then
`Ignition: timed out while fetching config from config drive (cidata)`.
No SSH key, no hostname, no units — yet the machine boots fine.

**Cause:** FCOS's `proxmoxve` ignition platform reads its config from the
**cloud-init cidata drive**. `fw_cfg` alone is *not* the documented channel and does not
replace it. Without `--ide2 <storage>:cloudinit` there is no cidata device to read.

**Fix:** `--ide2 <storage>:cloudinit` **plus** `--cicustom vendor=<storage>:snippets/<file>`.
`vendor` is the correct slot — `qm cloudinit dump <vmid> vendor` is *not* a valid subcommand
(only `user`, `network`, `meta`), so verify by mounting the ISO:

```bash
mount -o ro /dev/zvol/pool/vm-<vmid>-cloudinit /mnt
cat /mnt/vendor-data | head -c 200     # should be your ignition JSON
```

### 2a. The `ignition.firstboot` marker

The proxmoxve image's GRUB `05_ignition.cfg` only puts `ignition.firstboot` on the kernel
cmdline while `/ignition.firstboot` exists on the extboot partition (p3). The image ships
*with* it, and `coreos-ignition-firstboot-complete` deletes it after the first run. So:

- Fresh image → Ignition runs once. Correct.
- Re-arming it (`touch` on p3) makes Ignition run again — **but see §5, this is a trap.**

---

## 3. Firmware: do not use OVMF

**Symptom:** `WARN: no efidisk configured! Using temporary efivars disk.` on every boot,
plus assorted boot weirdness.

**Cause:** I added `--bios ovmf` because "FCOS wants UEFI". It does not — the proxmoxve
artifact ships a BIOS boot partition (GPT p1) and the upstream recipe uses the **SeaBIOS
default**. Adding OVMF without a persistent `efidisk0` gives you throwaway NVRAM each boot.

**Fix:** no `--bios`, no `--machine q35`, no `efidisk0`. Also use `virtio-scsi-pci`, not
`virtio-scsi-single`.

---

## 4. Egress checks: never use `curl -f`

**Symptom:** `fleet-provision: no ghcr.io egress` after 6 minutes, on a machine with working
internet.

**Cause:** `curl -fsSI https://ghcr.io` and `curl -fsS https://ghcr.io/v2/` both fail,
because ghcr.io answers **405** on `/` and **401** on `/v2/`. `-f` turns any 4xx into a
non-zero exit.

**Fix:** reachability only — no `-f`:

```sh
curl -sS --max-time 10 -o /dev/null https://ghcr.io/v2/ >/dev/null 2>&1
```

This still fails on DNS/TLS/connect errors, which is the actual thing being tested.

Related: `rpm-ostree rebase` on stock FCOS requires **`--bypass-driver`** —
updates are owned by Zincati, and without the flag it refuses with
`error: Updates and deployments are driven by Zincati (zincati.service)`.

---

## 5. Do NOT clone the golden template (the biggest dead end)

**Symptom:** a clone boots to the emergency shell with
`useradd: group 'adm' does not exist` / `'wheel' does not exist`, and
`Ignition failed: failed to create users/groups`.

**Cause:** two things compounding.

1. On a cloned disk, FCOS's **`coreos-gpt-setup`** regenerates the root filesystem UUID and
   rewrites the bootloader *mid-boot*. `/sysroot` is then half-mounted when Ignition runs, so
   `useradd --root /sysroot` reads a group database that isn't there.
2. **Ignition is one-shot per system by design.** Re-arming `ignition.firstboot` to give each
   clone its own config makes it replay, and the log says so plainly:
   `WARNING: Ignition previously ran ... Ignition is not designed to run more than once per system.`

**Fix:** don't clone. Import the image per node (`--scsi0 <storage>:0,import-from=<qcow2>`) so
every node gets a genuine first boot. This costs ~1 min/node of copy and works.

Consequences worth remembering:

- Masking `coreos-ignition-unique-boot` is **not** sufficient; `coreos-gpt-setup` is the one
  that rewrites the root UUID.
- `qm clone --full` also thick-provisions 40 GiB per node (`refreservation`), so cloning was
  both wrong *and* wasteful. `import-from` lands ~3 GiB used per zvol.

---

## 6. Ignition `enabled: true` is not what you think

**Symptom:** a unit declared with `enabled: true` and `contents:` never runs;
`systemctl is-enabled` says `disabled`, and `/etc/systemd/system-preset/20-ignition.preset`
exists instead of a `.wants` symlink.

**Cause:** on a *re-run*, Ignition writes a systemd **preset**, and nothing applies presets at
boot time.

**Fix:** create the symlink explicitly:

```yaml
storage:
  links:
    - path: /etc/systemd/system/multi-user.target.wants/myunit.service
      target: /etc/systemd/system/myunit.service
```

---

## 7. Units that rebase must be idempotent

**Symptom:** node reboots forever, no network.

**Cause:** a oneshot that unconditionally does `rpm-ostree rebase` then `systemctl reboot`
runs again on every boot. After the first run the rebase is a no-op and the reboot is not.

**Fix:** guard at the top of the post-rebase branch:

```sh
if rpm-ostree status --booted 2>/dev/null | grep -q "${UCORE_IMAGE}"; then
  systemctl enable --now cockpit.service qemu-guest-agent.service 2>/dev/null || true
  exit 0
fi
```

The image name must come from `${UCORE_IMAGE}`, not be hardcoded: a node already booted on the
fleet image that greps for `ublue-os/ucore` never matches, rebases to the same ref and reboots
forever (§14 records the loop; `templates/fleet.ign.butane:79` is the guarded form).

---

## 8. Cockpit on uCore is a Podman container

uCore ships the Cockpit **RPMs** (`cockpit-bridge`, `cockpit-system`, `cockpit-files`,
`cockpit-networkmanager`, `cockpit-podman`, `cockpit-storaged`, `cockpit-selinux`) but
deliberately **not** `cockpit-ws`. `cockpit.service` runs `quay.io/cockpit/ws:latest` as a
container. It is **disabled by default**.

```sh
sudo systemctl enable --now cockpit.service   # then https://<ip>:9090
```

- Do not test with `rpm -q cockpit` — that package is absent by design.
- `cockpit-files` is the file manager for the ops class; no extra layering needed.
- It cannot be enabled from Ignition on stock FCOS, because the unit only exists after the
  rebase. Enable it from the provisioning script's post-rebase branch.
- Not pinned to a digest, by decision: uCore should pivot its own updates.

---

## 9. PVE 9.2 CLI notes

| Thing | Reality |
|---|---|
| VMID namespace | shared with LXC — an LXC CT with the same ID blocks `qm` commands silently |
| Import | `qm set <vmid> --scsi0 "<storage>:0,import-from=<file>"` (the old `scsi0=...,import=` form is gone) |
| `qm clone` + `--storage` | `parameter 'storage' not allowed for linked clones` |
| Storage stanza | `content images,snippets` — a bare `snippets 1` line makes PVE reject the whole section with `unable to parse value of 'snippets'` |
| Storage header | `type: name` (e.g. `dir: fleet`), not `name: type` |
| Guest agent | `--agent enabled=1` needs a **cold QEMU start**; a guest reboot does not add the virtio-serial port |
| `qm agent <id> ping` | useful liveness probe that does not depend on the guest network |

---

## 10. Networking: PVE cloud-init net config is ignored by FCOS

**Symptom:** `--ipconfig0` is set but the guest has no address.

**Cause:** PVE's `network-config` names the NIC `eth0`; the virtio device is `ens18`. FCOS has
no cloud-init agent to reconcile it.

**Fix:** set the address in the guest with NetworkManager (`nmcli con add ... ipv4.method manual`).
Note the interface name is `ens18`, and `nmcli -t -f DEVICE device` also lists `podman0` and
`veth*`, so filter on type:

```sh
nmcli -t -f DEVICE,TYPE device status | awk -F: '$2=="ethernet"{print $1; exit}'
```

---

## 11. Where per-node identity lives

`/etc` on the *deployment* (`/ostree/deploy/<os>/deploy/<hash>.0/etc`) is the **immutable image
copy**; writing there from the host does nothing. Only the running system (or Ignition) sees the
result. This cost hours. If you must touch a stopped disk, the writable state is under
`/ostree/deploy/<os>/var`, not the deployment's `/etc`.

Consequence: per-node hostname/IP/keys are handled by Ignition at first boot
(`templates/fleet.ign.butane`), never by host-side disk surgery.

---

## 12. Verification

`scripts/spike/50-verify.sh` — non-destructive, exit 0 on pass:

```
PASS: booted deployment: ostree-unverified-registry:ghcr.io/ublue-os/ucore:stable-20261122
PASS: static IP 10.10.10.99/24
PASS: qemu-guest-agent responds
PASS: 2 deployments present (rollback available)
PASS: cockpit RPMs present (cockpit-files-...)
PASS: cockpit :9090 container serving (HTTP 200)
```

Rollback was exercised by hand on 190: `rpm-ostree rollback --reboot` → FCOS → rollback → uCore.
Both directions clean, both deployments retained. Add `--rollback` to the verify script to repeat it
(two guest reboots, ~4 min).

---

## 13. Lesson

FCOS/uCore is **immutable and one-shot**. Fight that (host-side disk edits, replaying Ignition,
cloning a booted machine) and you get emergency shells that look like hardware faults. Work with
it (image + Ignition + import per machine) and each step is boring and repeatable.

---

## 14. Fleet OS image (BlueBuild)

Built by `.github/workflows/os.yml` from `recipes/fleet.yml`, following
`github.com/jcpowermac/os`. Published as **`ghcr.io/jcpowermac/pumpkin-os`**
(tags: `latest`, `stable`, `45`, `<sha>-45`, `<date>-45`), public — anonymous pull, no
credentials on the nodes. BlueBuild writes everything but `stable`; `promote-os` is the only
thing that moves `stable`, which is the tag the production nodes follow.

**Why an image instead of `rpm-ostree install sssd`:** layering is per-node drift.
One recipe is answerable from git.

### What it actually adds

Only what uCore is missing. Verified on `lobby` (201) after rebase:

```
sssd-2.13.2  sssd-ldap-2.13.2  sssd-tools  oddjob-mkhomedir-0.34.7  qemu-guest-agent
```

### BlueBuild specifics

- **Use `type: dnf`, not `type: rpm-ostree`.** The rpm-ostree module aborts in a
  container build: `error: This system was not booted via libostree`.
- **BlueBuild signs by default** and hard-fails without a keypair:
  `Unable to find private/public key pair`. Pass `build_opts: --no-sign` until a
  `SIGNING_SECRET` + `cosign.pub` + `- type: signing` exist.
- Keep the `mkdir -p /var/lib/rpm-state` script: rpm `%pre` scriptlets `touch` there
  and ostree container roots have an empty `/var`.

### uCore already ships the Cockpit sshd drop-in — do not add another

I claimed twice that uCore lacks `Include /etc/ssh/sshd_config.d/*.conf`. Both were
wrong: the grep ran as `core`, failed with `Permission denied`, and the empty output
read as absence. With `sudo`:

```
/etc/ssh/sshd_config:15:            Include /etc/ssh/sshd_config.d/*.conf
/etc/ssh/sshd_config.d/90-enable-localhost-passwords.conf:
  # uCore modification
  # enables Cockpit web login without exposing password auth to network
  Match Address 127.0.0.1,::1
    PasswordAuthentication yes
```

That is exactly what the Cockpit docs tell you to write, already present. Confirm with:

```sh
sudo sshd -T -C addr=127.0.0.1,user=core | grep -i ^passwordauthentication   # yes
sudo sshd -T -C addr=10.10.10.1,user=core | grep -i ^passwordauthentication  # no
```

**Lesson: any `grep` on `/etc/ssh/sshd_config` or `/etc/sssd/**` must run with `sudo`,
and a permission failure is not evidence of absence.**

### Rebasing a node onto it

```sh
sudo rpm-ostree rebase --bypass-driver \
  ostree-unverified-registry:ghcr.io/jcpowermac/pumpkin-os:stable
sudo systemctl reboot
```

`:stable` is the tag the production nodes follow (`OS_TAG` in `configs/pins.env`); `:latest` was
the canary's channel (`OS_TAG_CANARY`, node 202 only) and a hand-rebase onto it put a production node
on the daily unreviewed build. **Since 2026-12-02 nothing follows `:latest` at all** — the canary node
was removed, and an unreleased build (OS or server) is proven on a throwaway VM that gets destroyed
(`scripts/fleet/45-prove-release.sh`, operations.md §5.5).

**`rpm-ostree` no-ops when the ref string is unchanged** (`error: Old and new refs are
equal`). To pick up a new build of the same tag, rebase by digest:

```sh
ostree-unverified-registry:ghcr.io/jcpowermac/pumpkin-os@sha256:<digest>
```

### HAZARD: `fleet-provision` will revert a pumpkin-os node

`templates/fleet.ign.butane`'s guard is
`rpm-ostree status --booted | grep -q "${UCORE_IMAGE}"`. It used to hardcode `ublue-os/ucore`,
and this is why it no longer does: a node booted on `ghcr.io/jcpowermac/pumpkin-os` did **not**
match the old name, so the unit would rebase it back to uCore and reboot — a loop. Matching on the
image the node is being rendered to rebase onto is right for the spike base and for the fleet
image. Nodes rebased by hand still need `fleet-provision` disabled first (done on 201).

---

## 15. authentik LDAP: the bind flow is the provider's `authorization_flow`

Full story in `docs/ldap-handoff.md` §10. The one-liner that will trip you up again:

**The Go LDAP outpost executes the provider's `authorization_flow` on every bind — it
never reads `authentication_flow`.** Server side: `LDAPOutpostConfigSerializer` sets
`bind_flow_slug = authorization_flow.slug` (fetched by the outpost at
`/api/v3/outposts/ldap/`).

- Symptom when misconfigured: bind "passes" (empty auth flow = passes for anyone), then
  the outpost's `GET /api/v3/core/users/me/` 403s (`auth_via: unauthenticated` in the
  `authentik-server` log) → `ldap_bind: Operations error (1)` + outpost log
  `failed to get user info`. Wrong passwords also pass, until you catch it.
- Current state (2026-11-23, verified working): `fleet-ldap` provider (pk 1) has
  **both** `authentication_flow` and `authorization_flow` = `ldap-bind`
  (identification → password → user_login, `authentication: none`,
  `policy_engine_mode: all`). `ldapsearch` over `ldaps://127.0.0.1:6636` returns
  `result: 0 Success`; wrong password → `Invalid credentials (49)`.
- Next phase (handoff §8): sssd on the node → `authselect select sssd` →
  `getent passwd jcallen` → Cockpit. `sssd.conf` does not exist yet, on purpose.

## 16. Running the ghcr images on the uCore game VMs (lobby 201)

The images build fine in Actions, but *consuming* them on the uCore nodes had
four independent landmines. All fixed in `tasks/gameserver.py`; this is why each
exists:

1. **`podman run -d` dies with the SSH session that started it.** Rootless podman
   runs in a user cgroup scoped to the session; logind tears it down on logout and
   kills the container (clean `Exited (0)`, no error).
   Fix: `sudo loginctl enable-linger core`. Symptom without it: container "Up" during
   the pyinfra run, `Exited (0)` seconds after `Disconnecting from hosts`.
2. **Data dir ownership must be set inside podman's uid namespace.** The container
   runs as uid/gid 1000, but podman for `core` remaps uids (subuid `524288`). A
   host-side `chown 1000:1000 /srv/<node>/data` makes the dir *root-owned inside the
   container* → entrypoint `mkdir /data/plugins: Permission denied` loop.
   Fix: `podman unshare chown -R 1000:1000 /srv/<node>/data`.
3. **`--network=host`, not the default pasta.** Rootless default netns (pasta with
   `--config-net`) gave the guest the *host's own IP* (10.10.10.54) and the
   host→guest forward never delivered: TCP connects, handshake times out, and
   `cat /proc/net/tcp` inside the guest shows only the LISTEN socket, never an
   ESTABLISHED one. `--network=host` sidesteps it entirely (one server per VM).
4. **firewalld (FedoraServer zone) drops the game port.** uCore enables firewalld
   with only ssh/cockpit open; the port bind lands on the host interface and is
   dropped. Fix: `firewall-cmd --add-port=25565/tcp --permanent && reload`.
   **Survives an OSTree rebase** — verified on 201 after the uCore → `pumpkin-os`
   rebase: `firewall-cmd --list-ports` still shows `25565/tcp 3000/tcp`, and the polkit,
   sudoers and sssd drop-ins are all there. rpm-ostree persists locally added `/etc`
   drop-ins; only state *inside* a file the base image also ships can be rewritten by its
   three-way /etc merge (`FedoraServer.xml.old`).
5. **The game container runs as `core`, so cockpit only shows it in a PRIVILEGED
   session.** Rootless podman puts it in core's store
   (`/run/user/1000/podman/podman.sock`); jcallen (uid 2007) has an empty store of his
   own. cockpit-podman finds *other users'* containers by scanning
   `/sys/fs/cgroup` for `libpod.*scope`/`podman-*.scope`, and that scan is
   `superuser: require` — so with a non-privileged session the panel is simply empty.
   **Do not conclude the grant is broken:** verify `sudo -l -U jcallen` lists
   `/usr/bin/cockpit-bridge`, `systemctl --user is-active podman.socket` (as core) is
   active, then click **Administrative access** in cockpit and confirm with the
   LDAP password (the deliberate no-NOPASSWD model). Privileged cockpit = root
   bridge, but it still sees core's containers via that cgroup scan — root's own
   podman store holds only cockpit's `ws` container, which is why checking
   `sudo podman ps` disproves nothing.
   **The scan runs once, in `componentDidMount`, and nothing re-runs it when the
   session is later elevated** (cockpit-podman 132 only listens for
   `locationchanged`). Elevating while the Podman page is open leaves it empty —
   **acquire Administrative access first, then reload the Podman page**; that is
   the whole fix (confirmed 2026-11-25 on vanilla: after the reload the panel lists
   `vanilla`). The two silent outcomes go to the *browser* console, not the server:
   `unprivileged session, skipping detection of other users` vs `getInfo failed`
   (on any error the user is dropped from the list with no UI message).

   Before treating it as a node fault, note that lobby and vanilla measure
   **identically** on every input the plugin uses — same unit
   (`-v /:/host --pid host --privileged`), same scan output (`1 1000 core`), same
   container cgroup shape, same socket ownership, same sudo grant, no AVCs. There is
   nothing to diff between machines; the state that decides this lives in the
   browser.

   Verified on vanilla 2026-11-25, so the daemon side can be excluded in one shot
   (as root, all should be 200):
   ```sh
   sudo find /sys/fs/cgroup \( -name 'libpod.*scope' -o -name 'podman-*.scope' \) \
        -exec stat --format='%u %U' {} \;      # -> 1000 core
   sudo curl -s -o /dev/null -w '%{http_code}\n' \
        --unix-socket /run/user/1000/podman/podman.sock \
        http://d/v5.0.0/libpod/containers/json?all=true
   ```

6. **A `podman run` container blocks the quadlet unit that replaces it.** Quadlet's
   `ContainerName=<node>` is the name the old deploy used, so `systemctl --user start
   <node>.service` fails ("container name already in use") until the old one is gone. And
   `podman rm -f` is not the way to remove it: it SIGKILLs the JVM and a loaded world loses
   whatever it had not flushed. `tasks/gameserver.py` therefore hands it over with
   `podman stop --time 60` — the same grace the unit's `--stop-timeout` gives — and only when
   `<node>.service` is not already active, so the handover happens once and a redeploy never
   touches a container the unit owns.

**Verifying a server is really up:** `scripts/mc-ping.py <ip> 25565` does a real
protocol-777 status ping (varint framing; the server never acks the handshake — it
waits straight for the status request; status response is
`[packet id][string len][JSON]`). A plain TCP connect is not enough: pasta accepts
the SYN before it's proven it forwards.

## 17. Host-owned data disks: the disk a destroy must not reach

The fleet's rebuild path treats `scsi0` as disposable and keeps the world on a
**host-owned ZFS volume** attached as `scsi1` (`zfs create -V <size> pool/mcdata/<node>`
+ `qm set <vmid> --scsi1 /dev/zvol/pool/mcdata/<node>`). Two facts that decided it:

1. **A host-owned zvol survives `qm destroy --purge`.** Probed with a throwaway VMID (299):
   create `pool/test-mcdata`, attach it as `/dev/zvol/pool/test-mcdata`, `qm destroy 299 --purge`
   → the VM, its `scsi0` and its cloud-init drive are gone, `zfs list` still shows the zvol.
   `--purge` only removes storage *owned by the VM* (`vm-<id>-disk-N`); a host device is left
   alone. Symptom if you get this backwards: a destroy-and-recreate of a node deletes the world.
2. **PVE's own zvols are VM-owned and do not survive.** Today every node disk is
   `pool:vm-201-disk-0`-style (`qm config 201`), so the existing disks are exactly the kind
   `--purge` deletes — which is why the data disk has to be created outside the VM.

Consequences that the scripts now encode: `15-ensure-data-disks.sh` never destroys or
detaches, and refuses when an existing `scsi1` points somewhere else; `needs_format` is true
only for a device with no filesystem at all, so a non-XFS device makes the deploy refuse rather
than `mkfs` over a world; and migrating a node's old `/srv/<node>/data` moves the original tree
aside to `data.pre-zvol` instead of deleting it. The in-guest `/dev/disk/by-id` name for a host
zvol is still unverified on these nodes — until it is pinned, `data_device` falls back to
`FLEET_DATA_DEV` and fails loudly rather than mounting the first disk it finds.

**Unverified: hot-plug visibility.** The rebuild order runs `qm create` + `qm start` per node and
only then `15-ensure-data-disks.sh`, so `scsi1` is hot-added to a VM that is already running.
Whether the guest then sees the device (and its `/dev/disk/by-id` entry) without a reboot is
**unverified**. Symptom if it does not: the deploy's format step fails on `test -b <device>`.
The fix is `qm shutdown <vmid>` + `qm start <vmid>` for that node — never a different device.


## 18. Velocity modern forwarding: what a proxied backend's first boot really does

Proven locally on 2026-11-30 with the pinned images (`podman run --restart=always`, fresh
volume, `VELOCITY_SECRET=deadbeef`) for `papermc` 26.3-258, `fabric` 26.3-0.20.1 and
`neoforge` 26.2.0.95-p1. **Not yet proven:** a join through a live proxy (needs VM 205, so it
belongs to the ship step, not here).

**Symptom:** the deploy is green — the container is running, not `unhealthy`, and
`mc-ping.py` answers the status ping — but every player who connects is refused, and the node's
log shows `disconnected with reason: ...` for each attempt. Or, the worse variant: a client
that connects **directly** to `10.10.10.5x:25565` is admitted as any name it claims.

**Cause:** the file that carries a backend's forwarding secret is not the fleet's file, it is
the server's or the mod's own — `config/paper-global.yml`, `config/FabricProxy-Lite.toml`,
`config/proxy-compatible-forge.toml` — and those programs write it only once they have run. On
a volume's first boot the entrypoint's converge finds nothing to write the secret into. Paper's
own default for that key is `proxies.velocity.enabled: false`, and `server.properties` already
says `online-mode=false`, so a first boot is an offline-mode server with nothing verifying the
names it accepts. A status ping answers either way: the status endpoint is unauthenticated, and
that is exactly the half the operator's firewall covers.

**Fix (in `containers/lib/proxy-config.sh`, proven on all three images):**

- `converge_backend_frontdoor <data> <owned_config>` takes the owned config's path as a
  **required** argument. When that file does not exist, the converge leaves `online-mode=true`:
  this boot authenticates logins with Mojang instead of with a secret that is not there yet, and
  it says so:
  `velocity: /data/config/paper-global.yml does not exist yet — … this boot keeps online-mode=true rather than accepting any name a client claims`
- `proxy_warmup` then starts the server, stops it (SIGTERM, the same way the unit stops it) the
  moment the owned config appears, and exits 75 — `Restart=always` in the quadlet unit brings
  the server back a few seconds later, and that boot converges properly.
- If the server dies without ever writing the file (a removed mod, a crash loop), `proxy_warmup`
  gives up, says so, and lets the normal start happen: still authenticated. There is no restart
  loop, because the second boot finds the file present.

Measured cost: one extra boot on a fresh proxied volume — Paper reached a converged front door
in ~20 s and `RestartCount` 1; the config after it is `online-mode=false`,
`velocity: {enabled: true, online-mode: true, secret: '<hex>'}`. Idempotent from then on: the
same converge on an already-converged tree rewrites nothing.

---

## 19. `/opt/lib/plugin-seed.sh: No such file or directory` on the first start of a backend image

**Symptom:** the container dies in the first second, before the server's own log line:
`/opt/entrypoint.sh: line 31: /opt/lib/plugin-seed.sh: No such file or directory`. Nothing in
the test suite fails — the resolver tests, the manifest tests and `bash -n` on the entrypoint
all pass, because the two facts live in two files.

**Cause:** the entrypoint sources a helper the Dockerfile never copied. `containers/neoforge`
got `proxy-config.sh` when Task 5 added the seed call to its entrypoint, and never got
`plugin-seed.sh`; `papermc` and `fabric` had both.

**Fix:** the missing `COPY --chown=1000:1000 containers/lib/plugin-seed.sh /opt/lib/plugin-seed.sh`,
and `tests/test_container_libs.py`, which asserts that every `. /opt/lib/<x>.sh` an entrypoint
sources has a matching `COPY` in the image that runs it — for all four images, in `uv run pytest`.

---

## 20. NeoForge behind Velocity: what works, and the `NoSuchFieldError: ModConfig$Type COMMON` you get if the loader is bumped past PCF's MC 26.2 ceiling

**Works today** (`neoforge` 26.2.0.95 + Proxy Compatible Forge 1.3.1, pinned in
`containers/images.json`, run locally on a fresh volume):

```
[modloading-worker-0/INFO] [pcf/]: Initializing ProxyCompatibleForge on Minecraft 26.2 (NeoForge 26.2.0.95)
[minecraft/DedicatedServer]: Done (2.635s)! For help, type "help"
```

`proxy-compatible-forge-1.3.1.jar` lands in `/data/mods` from `seed_plugins`, and
`config/proxy-compatible-forge.toml` comes out `[forwarding] enabled = true`,
`mode = "MODERN"`, `secret = "<the hex from the unit>"`. Nothing hand-edits that file.

**Symptom if the loader moves past PCF's supported MC:** the server dies at mod construction,
during startup, with

```
java.lang.NoSuchFieldError: Enum entry ModConfig$Type COMMON was removed and can no longer be used
```

(or the shorter `NoSuchFieldError: ModConfig$Type COMMON`), because PCF 1.3.1 was compiled
against a NeoForge configuration enum that 26.3 removed. The two pins move together or the node
does not boot: `neoforge.version` `26.2.0.95-p1` ↔ the plugin's declared `mc: ["26.2"]`, and
`tests/test_manifest.py::test_plugins_declare_mc_for_their_image` is what fails when they drift.

**The one-commit upgrade path back to 26.3:** when upstream merges
[pasq-the-dev/proxy-compatible-forge#94](https://github.com/pasq-the-dev/proxy-compatible-forge/pull/94)
and releases it, bump `containers/images.json` in one commit — the `neoforge` entry's
`version`/`NEOFORGE_VERSION`/`NEOFORGE_SHA256` and PCF's `url`/`version`/`sha256`/`mc` together.
A loader bump alone is the failure above; the manifest test refuses it before CI builds anything.
---

## 21. Two things `mc-ping.py` says that are not health

The status ping is unauthenticated, so it answers for a backend whose forwarding is misconfigured
or absent, and it answers for a server in offline mode. It proves the port is bound and the
server finishes its handshake — nothing about who can log in. The two checks that do mean
something are the files (`grep -E '^online-mode' /srv/<node>/data/server.properties` and the
owned config's secret) and a real client login (docs/operations.md §Day-2: Velocity).

## 22. `Your configuration is invalid` 1.6 s into the proxy's first start

```
[18:50:20 ERROR]: Server 'minigames' for forced host 'minigames.example.com' does not exist
[18:50:20 ERROR]: Your configuration is invalid. Velocity will not start up until the errors are resolved.
```

The quadlet unit looks healthy and `restart counter is at 15` → `start-limit-hit`, so the failure
reads like an infra problem. It is the config: Velocity 4 **refuses to boot** over a forced host
that names a backend it does not have, and `default-velocity.toml` — extracted from the jar, which
is what `/srv/velocity/data/velocity.toml` gets seeded from — ships examples
(`minigames.example.com`, `factions.example.com`, `lobby.example.com`).

**`converge_velocity_toml` now empties `[forced-hosts]` on every boot.** It cannot be fixed once by
hand: the section survives in any `velocity.toml` written before the fix, so the converge has to
strip it for existing volumes too, which is the whole reason the fleet converges the file instead
of rendering it. A fleet with real DNS names in front of the proxy would set forced hosts here
instead of emptying them.

Reproduce in two seconds, without systemd in the way:

```sh
ssh core@10.10.10.52 'timeout 25 podman run --rm --network host -v /srv/velocity/data:/data:Z \
  -e JAVA_MEMORY=1G -e PROXY_BIND=0.0.0.0:24587 \
  -e PROXY_SERVERS=lobby=10.10.10.54:25565 -e PROXY_TRY=lobby \
  ghcr.io/jcpowermac/pumpkin-fleet/velocity:stable 2>&1 | head'
```

## 23. `Mount path /srv/lobby/data is not canonical (contains a symlink)`

```
systemd[1]: srv-lobby-data.mount: Mount path /srv/lobby/data is not canonical (contains a symlink).
systemd[1]: srv-lobby-data.mount: Failed with result 'resources'.
```

The deploy formats the zvol, writes the `.mount` unit, enables it — and the mount fails on every
uCore node, so the container never starts. uCore (and Fedora Atomic generally) ships **`/srv` as a
symlink to `var/srv`**, and a `.mount` unit will not accept a `Where=` that resolves through one.

Two things look like fixes and are not:

| tried | result |
|---|---|
| `Where=/var/srv/lobby/data` in `srv-lobby-data.mount` | `Failed to start …: bad unit file setting` — systemd derives a `.mount`'s name from `Where=` and ignores/mis-parses any other pairing |
| making `/srv` a real directory | `/srv` is in the ostree tree, which is read-only at runtime |

So the mount point, the quadlet's `Volume=` and its `ConditionPathIsMountPoint` all name the
canonical `/var/srv/<node>/data` (`SRV_ROOT` in `configs/pins.env`), and the unit filename is
derived from that path by `mount.unit_name()` — never spelled out. `/srv/<node>/data` keeps
working for everything that is *not* a `.mount` unit (a container bind, `findmnt`, `mountpoint`,
`ls`), which is why only the unit had to change.

`25-migrate-data.sh` finds the deploy's unit by grepping `Where=` for the canonical path instead of
naming `srv-<node>-data.mount`, so it survives the next OS that moves the mount point.

Prove any of this in one line, on a node:

```sh
ls -ld /srv && systemd-analyze condition 'ConditionPathIsMountPoint=/srv/lobby/data'
```

## 24. A GitHub release that names its loaders can hand a Paper server the *Forge* jar

Symptom, from a new test rather than from production: `resolve_github(plugin, "papermc")`
returns `opanel-forge-26.3-build-2.2.12.jar` for a **Paper** image — the wrong loader, with
`stale=False`, because the MC in that filename is a perfect match for the image's own `mc`.
The live `--bump` that pinned OPanel for `papermc` today happened to be right, so this is a
latent trap and not yet an incident: the call site passes `LOADERS[image["name"]]`, which is the
one spelling that works.

Cause: `resolve_github` picks the loader's jar with `loader in asset["name"]`, and when that
matches nothing it falls back to "assets that name no loader" — a fallback meant for repos that
ship one universal jar. Two things make it fire:

- `LOADERS` maps image names to loader words (`papermc` → `paper`), and the caller passes
  `LOADERS[image["name"]]`. Anything that passes the *image* name instead — a test, a future
  refactor, `--only`'s plumbing — matches no asset, because upstream names its jar
  `opanel-paper-…`, not `opanel-papermc-…`.
- The fallback's loader test was `l in LOADERS` on a **dict**, which iterates its *keys*
  (`papermc`, `fabric`, …) rather than its values (`paper`, …). So `opanel-forge-26.3` named
  none of the keys, counted as loader-agnostic, and won the MC-maximising pick.

Fix, both in `scripts/resolve_plugins.py`: normalise the argument through `LOADERS.get(...)`, and
treat "this release names loaders, just not ours" as a refusal instead of a fallback —
`ships jars for fabric/forge/neoforge/paper and none for velocity — refusing to install another
loader's jar`. A wrong-loader jar is not a bump with a caveat: on Fabric it is a crash at mod
construction, on Paper it is a plugin that loads and then misbehaves.

`tests/fixtures/github_opanel_2_2_12.json` records a multi-loader release and
`test_a_multi_loader_release_never_lends_another_loader_the_wrong_jar` pins all four verdicts,
including that `velocity` refuses. The 2.2.11 fixture could not catch this: it ships only
`fabric` and `forge` assets, and the fabric path dodges the trap by luck of the loader word.

## 25. A container proof on the laptop proves nothing about the fleet

The nodes are `x86_64` (`uname -m` on 201; `papermc:stable` pulls as `linux/amd64`). The laptop is
Apple Silicon, so every image it builds is `linux/arm64`. Verifying a plugin by building and
booting it locally therefore checks the manifest wiring, the sha256 gate, the install path and the
entrypoint — and says nothing about the architecture the fleet runs, which is exactly the axis a
server mod can fail on (bundled native libraries, `ldd`-probing launchers, JNI-backed stores).
It also misleads in the other direction: the same run passes on arm64 and can still fail on the
node.

In order of cost:

1. **Run it on the node it is meant for.** A throwaway container with its own volume and its own
   port cannot hurt the live server, and takes a minute:
   `podman run -d --name spike -v /tmp/spike:/data -e EULA=true -e JAVA_MEMORY=1G -p 3001:3000 <image>:<tag>`
   then read the log and `curl localhost:3001`. Delete it after.
2. **A scratch VM on pve3** when the thing under test is the OS, not the image.
3. `podman build --platform linux/amd64` and boot it under emulation only as a last resort: a
   Paper start that takes 13 s on a node takes minutes there, and slow enough to be skipped under
   time pressure is not a proof.

## 26. Proving an image by hand on a node: the volume needs the deploy's two handshakes

To verify `papermc:26.3-258-p4` on the real architecture, the honest move is a throwaway container
on the node it is meant for — same Podman, same JVM, its own volume and ports, so the live server
is untouched. Two failures show up before the server does, and both are the deploy doing work that
is invisible from a manual `podman run`:

1. `mkdir: cannot create directory '/data/plugins': Permission denied`, on a directory the invoking
   user owns. CoreOS enforces SELinux, and the quadlet mounts the data volume `:/data:Z`; without
   the label option the container domain cannot write the mount no matter what the Unix mode says.
2. Add `:Z` and it still fails, because the image runs as **uid 1000** and rootless Podman maps
   that into `core`'s subuid range (`/etc/subuid` says `core:524288:65536`, so the container's uid
   1000 is host uid **525287** — which is exactly who owns `/var/srv/lobby/data`). A directory
   owned by `core` is therefore unwritable from inside.

The recipe that matches what the deploy produces, without touching the live volume:

```sh
mkdir -p /var/tmp/spike
sudo chown --reference=/var/srv/lobby/data /var/tmp/spike      # copy the mapped-uid ownership
systemctl --user stop lobby.service                            # the node has ~3 GiB; two JVMs is one too many
podman run -d --name spike -v /var/tmp/spike:/data:Z -e EULA=true -e JAVA_MEMORY=1G \
  -p 3001:3000 -p 25599:25565 ghcr.io/jcpowermac/pumpkin-fleet/<image>:<tag>
podman logs -f spike        # until "Done ("; curl -s localhost:3001 wants a 200
podman rm -f spike; rm -rf /var/tmp/spike; systemctl --user start lobby.service
```

Two related facts, because they read as failures too:

- A `stable` promotion does **not** move a running container. The deploy pulls only when the image
  is absent; `podman-auto-update.timer` (00:01 UTC) is what cuts a node over. `systemctl --user
  start podman-auto-update.service` runs the same path by hand. Until it fires, `lobby` happily
  runs the previous digest while `:stable` points somewhere new, and the plugins in the volume
  still match the old image.
- The published `papermc`/`fabric`/`velocity`/`neoforge` images are **linux/amd64** and the nodes
  are `x86_64`. This laptop is arm64, so `podman build` here produces an image the fleet would
  never run, and `podman build --platform linux/amd64` boots a Minecraft server under emulation at
  a pace that tempts you into skipping the check.

## 27. A Fabric server does not refuse a Paper world politely, it crash-loops

Symptom, from `lobby`'s papermc → fabric cutover (2026-12-02): the deploy's port wait fails, the
container is `active` and restarting, and the log says

```
[main/WARN]: Failed to load datapacks, can't proceed with server load. You can either fix your
               datapacks or reset to vanilla with --safeMode
java.util.concurrent.ExecutionException: java.lang.IllegalStateException: Overworld settings missing
```

above `Unable to read or access the world gen settings file! ... ./world/data/minecraft/world_gen_settings.dat`.

Operations.md §5.3 said the old type's leftovers are *inert*. That is true of `plugins/` and
`spigot.yml`, which Fabric never opens. It is false of `world/`: the new server reads it, decides the
world is corrupt in a way it cannot recover, and dies before binding the port — so the failure looks
like "the image is slow to boot", not like a world problem.

Fix: stop the unit, move `world`, `world_nether` and `world_the_end` aside, start again, and the new
server generates its own worlds. Nothing here deletes anything; the directories sit there as
`world.paper-pre-fabric` until someone decides.

**The rename needs `sudo`, and that surprises everyone:** the data dir and everything in it are owned
by the *container's* uid 1000 as the host sees it — a subuid (`525287` on this node), not `core`. So
`ls` shows a directory that looks like it belongs to the user you are logged in as and every write
inside it is `Permission denied`. Same reason `25-migrate-data.sh` runs as root.

## 28. A quadlet `Environment=` change does not reach a running container — for the proxy it also changes nothing a player can see

The node rename left `velocity.toml` on the proxy listing `plugins` and `vanilla` for a day and a
half. Nothing was wrong with the deploy: `tasks/proxy.py` writes the whole topology as
`Environment=PROXY_SERVERS=…` in the unit, and Velocity converges `[servers]`/`try` from those
**once, when it starts**. `systemctl --user start` is a no-op on a running unit (the same rule that
keeps a redeploy from bouncing a game server), so the unit was right, the config was stale, and both
the ping and `systemctl is-active` were green.

`tasks/proxy.py` now refuses when the unit is newer than the container's start time and names
`systemctl --user restart velocity.service`. A game node has the equivalent guard on the *image*
(§5.3); the proxy needed one on the *unit*, because its configuration lives in a file the software
owns and rewrites on shutdown, so no diff of the repo shows the drift.

## 29. A red `tests` job silently un-publishes the images from the push that followed it

`build` needs `tests`, and the matrix is *only the images whose entry changed* against the previous
commit. So a push that fails shellcheck builds nothing, and the next green push diffs against that
push — `images.json` unchanged, empty matrix, `build` skipped legitimately. The images from the
red run are never built by anything afterwards, and the registry looks merely "not yet updated".

Two levers, both in containers/README.md step 5: fix the red (`uv run shellcheck …`, note shellcheck
ships in the venv as `.venv/bin/shellcheck` via `uv run`), then dispatch
`gh workflow run containers.yml -f image=<server>` to force that server through the matrix. And a
newly named image has no `stable` at all until it is seeded: dispatch
`-f image=<server> -f digest=<digest of its version tag>`, which is a retag and costs no build.

`shellcheck` also refuses the repo's own `REPO=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)`
idiom with SC1007 — it reads the empty assignment prefix as `VAR= cmd`. Only `scripts/fleet/*.sh` are
linted, which is why the same line in `tests/*.sh` is quiet; the two edge scripts carry a
`# shellcheck disable=SC1007` with the reason rather than a change to the idiom.

## 30. Hangar says Via supports "Velocity 3.4–4.2.1" and the proxy is 4.3.1

Moving the Via* suite from `knighted` to the proxy looked blocked: every Via release declares
`VELOCITY: ["3.4-4.2.1"]` (ViaRewind: `3.4-3.5`), so a `platform=VELOCITY` lookup with the fleet's
proxy version answers **nothing** — `?platform=VELOCITY&platformVersion=4.3.1` → `[]` — and
`scripts/resolve_plugins.py` would have reported "no build for MC 26.3". Two things were behind it.

**Hangar's `platformVersion` means the platform's own version.** On `PAPER` it is the Minecraft
version (so `26.3` works, and is what the resolver queries with); on `VELOCITY` it is the *proxy*
version, so `platformVersion=26.3` is empty for a reason that has nothing to do with Minecraft. The
declaration itself (`platformDependenciesFormatted`) reads `{"PAPER": ["1.8-26.3"], "VELOCITY":
["3.4-4.2.1"]}` — a range someone types, not a test result. ViaVersion's own CI builds against
`velocity-api 3.4.0` (`gradle/libs.versions.toml`), which says the range tracks what upstream has
bothered to name, not what it rejects.

**It is the same jar either way.** The `PAPER` and `VELOCITY` download entries of ViaVersion 5.12.3
have the same `sha256Hash` (`8dec6b62…`), the same size and the same URL — Hangar serves one binary
under two platform keys. So the manifest keeps the `/PAPER/` url and `mc: ["26.3"]`, and the
resolver keeps asking `PAPER`: that query *is* the MC-compatibility oracle for these bytes.

Whether the declared ceiling stops it loading was measured, not argued — the fleet's exact proxy jar
(fill-data object id verified) plus ViaVersion 5.12.3, ViaBackwards 5.12.3 and ViaRewind 4.2.0 in
`./plugins`, on the fleet's own base image:

```sh
podman run --rm --platform linux/amd64 -v "$PWD":/data:z -w /data \
  docker.io/eclipse-temurin:25-jre-ubi10-minimal java -jar /data/velocity.jar
```

```
Loaded plugin viaversion 5.12.3 …   Loaded plugin viabackwards 5.12.3 …
Loaded plugin viarewind ${version} …        Loaded 4 plugins
[viaversion] ViaVersion detected lowest supported version by the proxy: 1.7.2-1.7.5 (4)
[viaversion] Highest supported version by the proxy: 26.3 (777)
Done (14.25s)!
```

No load failure, no exception, and `${version}` is upstream's own unexpanded token in ViaRewind's
`velocity-plugin.json`.

**The announced floor depends on forwarding mode, and this is the part that changes behaviour.** The
same image, same jars, one converged key apart:

| `player-info-forwarding-mode` | lowest client Via accepts | oldest client that can play |
|---|---|---|
| `none` (upstream default) | `1.7.2-1.7.5 (4)` | 1.7 |
| `modern` (what this fleet runs) | `1.13 (393)` | 1.13 |

ViaVersion will not take a client below 1.13 through a proxy that signs identity, which is the
right call — the forwarding handshake is a login custom payload, and custom payloads start at 1.13.
ViaRewind's 1.7/1.8 support is therefore unreachable here no matter what it registers. It matters
because `knighted` ran Via *without* a proxy in front of it: through the proxy the fleet's floor moves
from 1.7 up to 1.13, and 1.7–1.12 players who could reach `knighted` directly cannot reach anything.
Decide that on purpose (`docs/operations.md` §5.11), don't discover it in a support message.

What this does **not** prove: translation under real play, or x86_64-native execution — the runs were
emulated on the laptop (§25). Two useful side-effects: Velocity prints `Done (…)!` like Paper, so
`verify-plugins.py` needed no proxy-specific startup signature; and because `plugin-seed.sh` retires
names an image stops bundling, the Via jars leave `knighted`'s volume by themselves on its next
start — a stale copy would otherwise keep loading and put translation back on a backend.

## 31. An `online-mode=false` server writes `white-list=true` into `server.properties` by itself

Symptom: a node nobody configured has `white-list=true`, `whitelist.json` is `[]`, `ops.json` is
`[]`, so every login dies with `You are not whitelisted on this server!` and it reads like a hand
edit someone forgot.

Cause: on a first boot with `online-mode=false` and no `white-list` key, the server decides offline
mode means "lock the doors" and **writes `white-list=true` into `server.properties`**. Verified
2026-12-02 on a throwaway Paper 26.3-258 container: the file gained the key with no one having set
it, the SoulFire bot got the whitelist kick, and after writing `white-list=false` explicitly the
same offline-mode server let the bot in and kept the value across restarts — so an explicit `false`
is honored and is the fix.

Why it is not a one-node story (measured on pve3 the same day): `lobby` is `online-mode=false` and
`white-list=true` (forced, and it will come back if that data dir is ever re-seeded while offline);
`knighted` and `survival` are `online-mode=true` and still carry `white-list=true` — stale from the
weeks they ran proxied/offline; `neoforge`, never proxied, is `false`. The handoff table already
tracks "add names or turn the whitelist off" as the let-people-in action (edge-handoff.md open work
row 3); this is why three of four nodes are in that state rather than one.

Also from that spike, since it will bite the same way again: `grep`-ing for the throttle was a dead
end — Paper 26.3's `paper-global.yml` carries the *message* `messages.kick.connection-throttle` with
no such setting left to tune, and a `Connection throttled!` disconnect with **zero** matching lines in
the server log is the *client* throttling its own reconnects.

## 32. A deploy goes green, the port answers, the plugins verify — and the container never saw the unit's new `Environment=` line

Symptom: `knighted` was in `PROXY_NODES`, its quadlet unit had `Environment=VELOCITY_SECRET=…` and
`Environment=PROXY_ONLINE_MODE=true`, `tasks/gameserver.py` finished 39 operations green including
"answers on 25565" and "the declared plugins loaded" — and the node still had `online-mode=true`,
Paper's `proxies.velocity.enabled: false`, and an empty secret. `podman exec knighted printenv
VELOCITY_SECRET` printed nothing while `grep Environment= ~/.config/containers/systemd/knighted.container`
printed the value. Measured 2026-12-02, on three of the four nodes at once.

Cause: the deploy's last unit step was `systemctl --user daemon-reload && systemctl --user start
<node>.service`. **`start` on an already-running unit is a no-op** — the deliberate choice that
stops every redeploy from bouncing a live server (AGENTS.md's first gotcha) — so a quadlet change
that *needed* a restart got none. Everything the deploy checks afterwards ran against the old
container, which is why the run was green.

The trap generalises: any check that only inspects **files on the host** or **the server's answers**
will bless a container that is not running what the unit says. `podman inspect` / `printenv` on the
running container is the only surface that shows the truth.

Fix: `render_quadlet.start_command()` compares the unit's `Environment=` lines against the running
container's environment and issues `restart` instead of `start` when they disagree (and names the
key, so the bounce is not a surprise). `tests/test_quadlet_start.py` runs the generated shell
against stub `systemctl`/`podman` — drift restarts, no drift leaves a live server alone, a stopped
unit just starts.

Two things this was **not**, both worth not chasing again: `_yaml_set` handles Paper's nested
`proxies: → velocity:` block correctly (reproduced against the node's real `paper-global.yml`), and
`converge_backend_frontdoor` writes `online-mode=false` + the secret as designed. The converge never
ran because the container it runs inside did not have `VELOCITY_SECRET` set.


## 33. `--limit a,b,c` matches nothing, pyinfra says so in one line you will not read, and exits 0

`uv run pyinfra -y inventory/hosts.py --limit knighted,survival,neoforge tasks/gameserver.py` printed
`No host matches found for --limit pattern: knighted,survival,neoforge` and then ran the empty task
list through "Beginning operation run" to a results table whose Grand total row is all dashes —
`Grand total - - - -` — with exit code **0**. Nothing was deployed. Measured 2026-12-02.

So the two signals that a pyinfra run did work are the host list at the top of the output and the
numbers in the Grand total row; a dash there means zero operations, and zero operations is not an
error. Deploy the nodes one name at a time (a single name does match), or check the count:

```sh
uv run pyinfra -y inventory/hosts.py --limit "$n" tasks/gameserver.py 2>&1 | tee /tmp/dep-$n.log
grep -E "No host matches|Grand total" /tmp/dep-$n.log   # dashes here = nothing happened
```

## 34. Proving a node moved onto a promoted image: two checks that look decisive and are not

Rolling `stable` onto new digests and confirming it landed, 2026-12-02. Two false "STALE" reports
from my own checks, then the ones that work:

1. **`podman inspect <c> --format '{{.Image}}'` is the image *config* ID**, not the registry digest.
   `scripts/promote.sh` and `ghcr` talk manifest digests (`sha256:16b2fe98…`), podman's `.Image` and
   `--no-trunc .ID` talk config digests (`sha256:a9e3aa8d…`). They are different hash spaces and
   comparing them says "no match" forever. The column that holds the manifest digest is
   `podman images --digests`, and it refreshes on pull — that is the value to compare against what
   you promoted.
2. **`systemctl --user start podman-auto-update.timer` starts nothing.** A `*.timer` unit only arms
   the schedule; the job is `podman-auto-update.service`. The nudge is
   `systemctl --user start podman-auto-update.service` (operations.md already said so; I reached for
   the timer anyway, watched the unit report "Started", and concluded the rollout had failed).
   `systemctl --user show podman-auto-update.timer -p LastTriggerUSec --value` is the tell: `0` or
   last night's timestamp means the job never ran.

What actually proves the move, in this order: `podman auto-update --dry-run` says `pending` (the new
bytes are known and the container is not on them yet); after the service runs,
`podman images --digests` for `:<channel>` equals the promoted digest; and the container was created
from that channel (`podman inspect <c> --format '{{.Config.Image}}'`).

Then believe the **content** before believing the digests: `knighted` at `-p5` no longer ships the Via
jars, and `podman exec knighted ls /data/plugins` proved it — while still showing `ViaVersion/
ViaBackwards/ViaRewind/` **directories**. Those are the plugins' data dirs from the revision that did
carry them; a plugin that moves out of an image leaves its state behind. Inert here, but do not read
those directory names as "the move did not ship".


## 35. Velocity authenticates; the *backend* whitelists — and refuses un-forwarded logins (both measured)

Question that looked obvious and was not: "all authentication happens at the proxy, so does a
backend's whitelist even matter?" Measured end to end, 2026-12-02.

- **Authentication is the proxy's job; the whitelist is not authentication.** `velocity.toml` on the
  live proxy contains **zero** occurrences of `whitelist` — Velocity has no whitelist at all, which is
  why third-party "Velocity Whitelist" plugins exist. Admission is decided by whichever server accepts
  the login, so after the proxy has verified a Mojang profile it hands the player to a backend that
  applies its *own* `white-list`/`whitelist.json` to the forwarded name.
- **Measured kick.** Paper 26.3, `online-mode=false`, `white-list=true`, `whitelist.json` = `[]`, no
  proxy anywhere in the path (a local throwaway), SoulFire with an offline account:
  `Disconnecting capbot01 (/127.0.0.1:62281): You are not whitelisted on this server!` — and with
  `white-list=false` on the same server, `capbot01 logged in with entity id 1`. Same binary, same
  version as `knighted`, so the same check runs after a forwarded login.
- So a proxied backend with `white-list=true` and an empty `whitelist.json` kicks **every** player the
  proxy sends it. Three of the four nodes were in exactly that state (see handoff row 3).

**The forwarding gate is real and it fires before the whitelist.** A direct connection carrying no
Velocity forwarding signature is refused by both software kinds in the fleet:

```
Fabric + FabricProxy-Lite:  Disconnecting capbot01 (/172.31.30.116:62155): This server requires you to connect with Velocity.
Paper   + proxies.velocity: Disconnecting capbot01 (/172.31.30.116:61860): This server requires you to connect with Velocity.
```
Blanking the mod's `secret` does **not** lift it (FPL still sends the login query and disconnects when
the client does not answer it), and **parking the mod out of the data dir does not lift it either**: the
entrypoint's seed converges declared mods back into `/data/mods` on the next boot (`FPL visible inside
container: 1` after `mv`). A mod declared in `containers/images.json` cannot be removed by hand on a
node — that is the deploy's job.

## 36. `podman run` of a fleet image on a node, without `--memory`, OOM-killed that node's server

Taking a measurement on `knighted` (202), I ran the fleet's own image as an ad-hoc container with the
node unit's `Environment=` lines and **no `--memory`**, on a VM with 3.8 GiB of RAM:

```
kernel: Out of memory: Killed process 24274 (java) ... UID:525287 oom_score_adj:200
knighted.service: failed (Result: start-limit-hit)  ·  ExecStart=... exited, status=137
```
Four kills in five seconds, then systemd stopped retrying: the node was down for ~10 minutes. The
victim was the *production* JVM, not the probe — a freshly starting container JVM carries
`oom_score_adj=200`, so the kernel picks it first regardless of how little RSS it has.

Two things to keep, both already written down somewhere and neither obeyed in the moment:

1. `configs/pins.env:111` — "`--memory 6g` inside a 4096 MB VM is not a limit, it is an OOM kill at
   peak load". `knighted` carries exactly this bug: its unit says `Memory=4g` on a **3.8 GiB** VM
   (`lobby`/`survival` have `3g`, `neoforge` 6g on a 7.7 GiB VM). The container limit protects nothing
   when it is above the machine.
2. Any ad-hoc container on a game node must carry `--memory` *and* `JAVA_MEMORY` (the image's entrypoint
   otherwise lets the JVM size itself from host RAM), and it must be a container you would accept being
   OOM-killed. Run measurements on the laptop or on the prove VM instead; with the nodes sitting at
   0.55–0.64 GiB available with their servers up, there is no slack to borrow.

## 37. SoulFire: the CLI flags I "found rejected" never existed, and its Velocity forwarding bypass is broken

Two claims from an earlier run of this spike were wrong, and the docs repeated them. Corrected against
SoulFire 2.10.10 (the latest release, 2026-12-01) with `--help` and the official
`docs/reference/cli-flags`:

- **These are not SoulFire options at all**: `--launch-mode`, `--bot-count`, `--bot-name-prefix`,
  `--account-name`, `--offline`, `--no-proxy`, `--config-dir`, `--soulfire-home`,
  `--protocol-override-version`. `--help` matches zero times for each. Nothing "regressed": they were
  invented, and the error was picocli doing its job.
- **The real contract** (space or `=` form both work): `--account-file <file> --account-type OFFLINE`
  (the **bot count is the account count** — there is no count flag), `--bot-address host:port`,
  `--bot-protocol-version "RELEASE|777"` (default, = Minecraft 26.3), `--bot-concurrent-connects`,
  `--bot-join-delay-min/max`, `--forwarding-bypass-{enabled,forwarding-mode,secret,player-address}`,
  and `-s/--start`. There is no per-run home flag: the CLI shares `~/.soulfire`, so accounts and bot
  state from an earlier spike are still there and will reconnect — read the **server's** log, not the
  client's, as the authority.
- **`--forwarding-bypass-*` does not work against Velocity modern forwarding.** With
  `--forwarding-bypass-forwarding-mode=MODERN` and the correct secret, every attempt threw on the
  server's login query, 45 times in 90 s, and the backend refused the client:
  ```
  java.lang.NullPointerException
      at java.base/java.util.Objects.requireNonNull(Objects.java:220)
      at com.soulfiremc.server.plugins.ForwardingBypass.onPacketReceive(ForwardingBypass.java:179)
  ```
  identically against Fabric+FPL and against Paper, and with `--forwarding-bypass-player-address` set.
  So SoulFire can drive a backend **only when that backend does not require forwarding** (verified:
  it joins a plain offline Paper in seconds). Upstream has no issue for it and no newer release.

## 38. Building a bot perf target: four walls, and the metric that needed no plugin

Measured 2026-12-02 while sizing the nodes (results in capacity doc §12). A load target has to be a
server that does **not** require forwarding (§37), and making one on a fleet-shaped VM hit:

1. **The entrypoint will not let the server be offline.** With no `VELOCITY_SECRET` the Paper entrypoint
   leaves `online-mode=true` — deliberate, an offline backend with nothing signing logins admits any name
   a client claims — so SoulFire's offline accounts get refused. For a throwaway bot target, bypass it:
   `Entrypoint=/bin/sh` plus a script that writes `server.properties` with `online-mode=false`. A fleet
   node must never be run that way.
2. **Quadlet `Exec=` cannot hold a shell script.** My inline
   `Exec=-c printf '...' > /data/server.properties; exec java ...` failed to *create* the container over
   and over, with nothing in the journal but `start-limit-hit`. Fix: keep the script in a file and bind
   mount it (`Volume=/var/home/core/perf/start.sh:/scripts/start.sh:ro,Z`, `Exec=/scripts/start.sh`).
   Also: `/var/srv` is root-owned, so a bind source for a throwaway goes in `~`, not `/var/srv`.
3. **The prove VM (191) is not a node.** `tasks/gameserver.py` runs `loginctl enable-linger core`; the
   prove script does not, so a `podman run -d` container read "Up" for the whole session and then
   `Exited (143)` — the quadlet unit is a *user* service, so without linger it dies with the session
   (§16). And firewalld blocks `25565`/`25575` from outside: `45-prove-release.sh` pings from **inside**
   the guest, so nothing ever needed those ports open, and "Connection refused" from the laptop means the
   firewall, not a dead server. Run it as a quadlet unit + `enable-linger` + two `--add-port` rules.
4. **SoulFire's own heap is the bot budget**, not the server's: ≈150 MB per bot. `-Xmx1g` died with
   `OutOfMemoryError: Java heap space` at the 5th join. 40 bots want `-Xmx6g`, 60 more `-Xmx7g`.

Because that target is deliberately insecure (offline mode, empty whitelist, RCON on), it does not
survive the session: `qm destroy 191 --purge` at the end, and a rerun starts from
`scripts/fleet/45-prove-release.sh --keep`. Do not leave VM 191 defined with `perf-k.service` enabled.

The metric was free: spark has **no plugin build on Modrinth** (only neoforge/fabric/forge, and their
`game_versions` stop at 26.1), but Paper 26.3 answers `/mspt` over RCON — `enable-rcon=true`, port 25575
— giving avg/min/max ms of a 50 ms tick budget, which is the whole TPS question. `podman update
--cpus=N` re-caps a *running* container, so a CPU sweep needs no restart and no bot rejoin.

And `gc.log` lies to a naive grep: the biggest `...ms` in the file was **1404 ms** from a *concurrent*
phase, while the worst real stop-the-world pause was **140 ms**. Filter on lines containing `Pause`.
