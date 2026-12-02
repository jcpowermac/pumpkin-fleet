"""Render the fleet's quadlet container unit and its reboot window, as text.

Keys are the ones podman-systemd.unit(5) documents, nothing invented. Two splits
matter: the container unit is a *user* unit (the server runs rootless as `core`, so
it cannot be a system unit), while the reboot window is a *system* unit because it
reboots the machine. And a quadlet unit can never be `systemctl enable`d — it is
generated into a generator directory on every daemon-reload — so boot persistence is
the `[Install]` section the generator applies, which is why it is emitted here.
"""
from pathlib import Path

REGISTRY_UNITS = "/etc/systemd/system"
FLEET_LIB = "/usr/local/lib/fleet"
PINS = Path(__file__).resolve().parent.parent / "configs" / "pins.env"


def pin(key: str) -> str:
    """One value out of configs/pins.env — the file is the only place channels live."""
    for line in PINS.read_text().splitlines():
        name, _, value = line.partition("=")
        if name.strip() == key:
            return value.split("#")[0].strip().strip('"')
    raise KeyError(f"{key} is missing from configs/pins.env")


def fleet_channel() -> str:
    """Every node runs the promoted channel — there is no node that runs the unreleased one.

    `PROVE_CHANNEL` (stable-next) exists to be proven and then promoted: an unpublished build is
    cycled through a throwaway VM by `scripts/fleet/45-prove-release.sh`, which is deleted either way.
    A canary node is a production node running the unproven build, and the fleet has outgrown that."""
    return pin("FLEET_CHANNEL")


def render_container_unit(
    node: str,
    image: str,
    channel: str,
    memory: str,
    java_memory: str,
    data_dir: str,
    env: list[tuple[str, str]] | None = None,
    require_data_mount: bool = True,
) -> str:
    """`image` is the repository reference without a tag; `channel` is the tag to follow.

    `env` is fleet knowledge the image cannot know (ports, backend addresses, the forwarding
    secret), arriving the way every other fleet value arrives: the unit is the desired state,
    the image is authoritative for what runs, and the entrypoint converges /data from both —
    the same contract `plugin-seed.sh` implements for jars.
    """
    # ConditionPathIsMountPoint is emitted in [Unit], which quadlet copies into the unit it
    # generates: a boot with the zvol missing or renamed then leaves the container stopped
    # instead of bind-mounting a plain directory on the OS disk and generating a new world.
    # UNPROVEN OFFLINE: podman-systemd.unit(5) documents [Unit] keys as copied, but
    # the generator is not exercised offline, and nothing here can prove a user manager
    # evaluates the key. A failed Condition* *skips* the start with no retry, so the deploy
    # could not see it if it were skipped — hence the deploy-side check after `start`, which
    # reports the condition and the mount state together when the unit comes back inactive.
    # `Before=user@1000.service` on the mount unit (scripts/fleet/mount.py) is what keeps the
    # mount ahead of the user manager at boot, so the condition should never fire at all.
    env_lines = "".join(f"\nEnvironment={k}={v}" for k, v in (env or []))
    # A workload with no data volume of its own (the proxy: spec §3 keeps 205 off a zvol) must
    # not carry the guard, or the condition is never true and the unit is skipped at every boot.
    guard = f"\nConditionPathIsMountPoint={data_dir}" if require_data_mount else ""
    return f"""\
[Unit]
Description=pumpkin fleet {node} ({image}:{channel}){guard}

[Container]
ContainerName={node}
Image={image}:{channel}
Network=host
Memory={memory}
Volume={data_dir}:/data:Z
Environment=EULA=true
Environment=JAVA_MEMORY={java_memory}{env_lines}
AutoUpdate=registry
RunInit=true
PodmanArgs=--stop-timeout 60

[Service]
Restart=always
TimeoutStopSec=90

[Install]
WantedBy=default.target
"""


def render_reboot_units(node: str, oncalendar: str) -> tuple[str, str]:
    """Return (timer, service): a randomised window, and the gate that decides."""
    timer = f"""\
[Unit]
Description=pumpkin fleet {node}: maintenance window for the staged OS update

[Timer]
OnCalendar={oncalendar}
RandomizedDelaySec=3600
Persistent=true

[Install]
WantedBy=timers.target
"""
    service = f"""\
[Unit]
Description=pumpkin fleet {node}: reboot if nobody is playing

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 {FLEET_LIB}/reboot-gate.py
"""
    return timer, service


def render_verify_units(node: str, image_name: str, data_dir: str) -> tuple[str, str]:
    """Return (timer, service): the node-side plugin check and what re-runs it.

    A *system* oneshot because it writes /run/fleet-verify.status and reads /etc/fleet,
    both root's; `After=<node>.service` is what the brief asks for, but the container is a
    *user* unit, so systemd cannot order across the two managers and the timer is what
    actually schedules the check. Without it `podman-auto-update.timer` could replace the
    container with a bad plugin set and /run/fleet-verify.status would keep the `ok` of the
    last deploy. The server runs rootless under `core`, so the log is read as core with its
    runtime dir — a plain `podman logs` as root looks in root's empty podman store.
    """
    timer = f"""\
[Unit]
Description=pumpkin fleet {node}: re-check that the declared plugins loaded

[Timer]
OnBootSec=60
OnUnitActiveSec=15min

[Install]
WantedBy=timers.target
"""
    service = f"""\
[Unit]
Description=pumpkin fleet {node}: did the declared plugins load?
# No effect: the container is a *user* unit and a system unit cannot order after it. The
# timer is what schedules this check; the line is kept only because the brief asks for it.
After={node}.service

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 {FLEET_LIB}/verify-plugins.py --image {image_name} --data-dir {data_dir} --container {node} --log-from "sudo -u core env XDG_RUNTIME_DIR=/run/user/1000 podman logs {node}"
"""
    return timer, service


def start_command(node: str, unit: str) -> str:
    """Start `<node>.service`, but only after proving the live container still matches the unit.

    `systemctl --user start` on a running unit is a no-op — deliberately, so a redeploy never
    bounces a live server. It also silently swallowed every quadlet change a deploy made: adding a
    node to `PROXY_NODES` pushes `VELOCITY_SECRET` and `PROXY_ONLINE_MODE` into the unit, the
    container kept booting with the *old* environment, so `online-mode` stayed true and the
    entrypoint's forwarding converge never ran — while every check the deploy makes afterwards
    (port open, plugins loaded) passed against that stale container. Measured on knighted,
    2026-12-02, where three of four nodes had been "deployed" this way and none of them were
    actually proxied.

    So compare the unit's `Environment=` lines against the running container's and `restart` when
    they disagree. Image moves stay with `podman-auto-update.timer`: a redeploy that changes
    nothing still does not cycle a server with players on it.
    """
    unit_name = unit.rsplit("/", 1)[-1]
    env_format = "{{range .Config.Env}}{{println .}}{{end}}"
    mem_format = "{{.HostConfig.Memory}}"
    return f"""systemctl --user daemon-reload
if ! systemctl --user is-active --quiet {node}.service; then
  systemctl --user start {node}.service; exit $?
fi
drift=0
oldIFS=$IFS
IFS='\n'
for kv in $(sed -n 's/^Environment=//p' {unit}); do
  kv=$(printf '%s' "$kv" | tr -d '"')
  [ -n "$kv" ] || continue
  key="${{kv%%=*}}"
  have=$(podman inspect {node} --format '{env_format}' \
        | awk -F= -v k="$key" '$1==k{{print substr($0, index($0, "=") + 1); exit}}') || true
  if [ "$have" != "${{kv#*=}}" ]; then
    echo "{node}.service: $key changed in {unit_name} — restarting the container"
    drift=1
  fi
done
IFS=$oldIFS
want_mem=$(sed -n 's/^Memory=//p' {unit} | head -1)
if [ -n "$want_mem" ]; then
  have_mem=$(podman inspect {node} --format '{mem_format}')
  want_bytes=$(awk -v v="$want_mem" 'BEGIN {{ u = substr(v, length(v), 1); n = v + 0
      if (u == "g" || u == "G") n *= 1073741824; else if (u == "m" || u == "M") n *= 1048576
      else if (u == "k" || u == "K") n *= 1024; printf "%d", n }}')
  if [ "$have_mem" != "$want_bytes" ]; then
    echo "{node}.service: Memory= is $want_mem in {unit_name} but the container runs at $have_mem bytes — restarting it"
    drift=1
  fi
fi
if [ "$drift" = 1 ]; then
  systemctl --user restart {node}.service
else
  systemctl --user start {node}.service
fi"""


def handover_command(node: str) -> str:
    """Shell that hands a pre-quadlet `podman run` container over to the unit.

    A container of the same name makes the unit's start fail ("name already in use"),
    and the old deploy's `podman rm -f` SIGKILLs the JVM — a loaded world loses the
    chunks it has not flushed. So stop with the same 60 s grace the unit uses, and
    only when the unit is not already the owner of that container.
    """
    return (
        f"systemctl --user is-active --quiet {node}.service && exit 0; "
        f"podman container exists {node} || exit 0; "
        # `podman stop` fails on a container already in state `exited` (the first-deploy case
        # after a crash or a hand stop), and `&&` would then skip the rm and fail the op.
        # `podman rm` without -f still refuses a running container, so no SIGKILL.
        f"podman stop --time 60 {node} || true; podman rm {node}"
    )
