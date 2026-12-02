"""tasks/gameserver.py is the only thing that writes a node's verify state.

Three things there go wrong silently in a deploy log: the volume path the check is given
(a jar directory instead of the volume root makes every healthy node report every jar
missing), the timer that keeps the verdict fresh after `podman-auto-update.timer` replaces
the container, and the expected-jar file of an image the node no longer runs. So these
assert on the operations the task actually emits, by executing it against stub pyinfra
modules.
"""
import base64
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
import render_quadlet  # noqa: E402

sys.path.insert(0, str(REPO / "scripts" / "fleet"))
import proxy as proxy_lib  # noqa: E402

SSH_HOSTNAMES = {
    "knighted": "10.10.10.55",
    "lobby": "10.10.10.54",
    "survival": "10.10.10.56",
    "neoforge": "10.10.10.57",
}
# The node's disks as `/dev/disk/by-id` lists them; the data disk's entry names the node.
BY_ID = {
    node: f"scsi-0QEMU_QEMU_HARDDISK_drive-scsi0\nscsi-0QEMU_QEMU_HARDDISK_{node}\n"
    for node in SSH_HOSTNAMES
}


def deploy_ops(
    node: str,
    blkid: str = "",
    pin_dev: str | None = None,
    by_id: str | None = None,
    proxy_nodes: list[str] | None = [],
    secret: str | None = "deadbeef",
    collected: list | None = None,
) -> list[tuple[str, dict]]:
    """The operations the task emits for one node, with its facts stubbed.

    `proxy_nodes` is `PROXY_NODES` and `secret` what reading the proxy's forwarding secret
    returns — None for a proxy whose secret cannot be read, which is the case that must stop a
    deploy. It defaults to *nothing proxied* rather than to `configs/pins.env`: the real value
    makes this suite reach the live proxy over ssh, so a proxied node passes on an operator's
    laptop and fails in CI, where 10.10.10.52 is unreachable. A test about proxying says so.
    deploy. `collected` receives the ops emitted before an exception, so a refusal can be
    asserted to have started nothing.

    `blkid` is what `blkid -o export <device>` reports for the data disk: "" on a device
    that has never been formatted, the real output once it has. `pin_dev` is
    `FLEET_DATA_DEV` as configs/pins.env would carry it, and `by_id` the node's own
    `/dev/disk/by-id` listing (default: one entry naming the node).
    """
    ops: list[tuple[str, dict]] = []
    real_nodes, real_fetch = proxy_lib.proxy_nodes, proxy_lib.fetch_secret
    if proxy_nodes is not None:
        proxy_lib.proxy_nodes = lambda: list(proxy_nodes)

        def fetch(ip, run=subprocess.run):
            if secret is None:
                raise SystemExit(
                    f"cannot read {proxy_lib.PROXY_SECRET_FILE} from core@{ip} "
                    "(configs/pins.env IP_VELOCITY)"
                )
            return secret

        proxy_lib.fetch_secret = fetch
    if pin_dev is not None:
        real_pin = render_quadlet.pin
        render_quadlet.pin = lambda key: pin_dev if key == "FLEET_DATA_DEV" else real_pin(key)

    pyinfra = types.ModuleType("pyinfra")

    class Host:
        name = node
        data = types.SimpleNamespace(ssh_hostname=SSH_HOSTNAMES[node])

        @staticmethod
        def get_fact(fact, **kwargs):
            command = kwargs["command"]
            if command.startswith("ls "):
                return BY_ID[node] if by_id is None else by_id
            if command.startswith("sudo blkid"):
                return blkid
            raise AssertionError(f"no fact recorded for {command}")

    pyinfra.host = Host()
    facts = types.ModuleType("pyinfra.facts")
    facts_server = types.ModuleType("pyinfra.facts.server")
    facts_server.Command = type("Command", (), {})
    facts.server = facts_server
    pyinfra.facts = facts
    operations = types.ModuleType("pyinfra.operations")
    files = types.ModuleType("pyinfra.operations.files")
    server = types.ModuleType("pyinfra.operations.server")
    files.directory = lambda **kwargs: ops.append(("directory", kwargs))
    server.shell = lambda **kwargs: ops.append(("shell", kwargs))
    operations.files, operations.server = files, server
    injected = {
        "pyinfra": pyinfra,
        "pyinfra.facts": facts,
        "pyinfra.facts.server": facts_server,
        "pyinfra.operations": operations,
        "pyinfra.operations.files": files,
        "pyinfra.operations.server": server,
    }
    saved = {name: sys.modules.get(name) for name in injected}
    sys.modules.update(injected)
    try:
        path = REPO / "tasks" / "gameserver.py"
        exec(compile(path.read_text(), str(path), "exec"), {"__file__": str(path)})
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
        if pin_dev is not None:
            render_quadlet.pin = real_pin
        proxy_lib.proxy_nodes, proxy_lib.fetch_secret = real_nodes, real_fetch
        if collected is not None:
            collected.extend(ops)
    return ops


def commands(ops) -> list[str]:
    return [kwargs["commands"] for kind, kwargs in ops if kind == "shell"]


def pushed(ops, fragment: str) -> str:
    """Decode the base64-to-tee payload written to a path containing `fragment`."""
    for command in commands(ops):
        if "base64 -d |" in command and fragment in command:
            payload = command.split("echo ", 1)[1].split(" ", 1)[0]
            return base64.b64decode(payload).decode()
    raise AssertionError(f"nothing was pushed to {fragment}")


def test_the_verify_unit_is_given_the_volume_root_and_the_container_name():
    ops = deploy_ops("knighted")
    unit = pushed(ops, "/etc/systemd/system/fleet-verify.service")
    assert "--data-dir /var/srv/knighted/data " in unit
    assert "--container knighted" in unit
    assert "/var/srv/knighted/data/plugins" not in unit


def test_the_deploy_installs_and_enables_the_verify_timer():
    ops = deploy_ops("knighted")
    timer = pushed(ops, "/etc/systemd/system/fleet-verify.timer")
    assert "WantedBy=timers.target" in timer
    assert any(
        "systemctl enable --now fleet-verify.timer" in command for command in commands(ops)
    ), commands(ops)


def test_the_deploy_removes_expected_lists_of_servers_this_node_does_not_run():
    """The expected list is named for the node, so the leftover it can only be: a node that was
    renamed, or a unit edited by hand. Either way `expected-plugins.<other>.txt` describes a server
    that no longer runs here, and `fleet-verify` would keep checking a dead set."""
    cleanups = [
        command
        for command in commands(deploy_ops("knighted"))
        if "expected-plugins" in command and " -delete" in command
    ]
    assert cleanups, "the deploy never removes another server's expected list"
    assert "! -name 'expected-plugins.knighted.txt'" in cleanups[0]
    assert "expected-plugins.*.txt" in cleanups[0]


def test_the_expected_list_is_the_manifest_declaration():
    assert pushed(deploy_ops("knighted"), "/etc/fleet/expected-plugins.knighted.txt").split() == [
        "LuckPerms.jar",
        "ViaBackwards.jar",
        "ViaRewind.jar",
        "ViaVersion.jar",
        "opanel-paper.jar",
    ]


# --- the world disk (Review Focus 6) ----------------------------------------------
DATA_DEV = "/dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_knighted"


def test_the_data_volume_is_a_mount_unit_and_never_an_fstab_line():
    ops = deploy_ops("knighted")
    unit = pushed(ops, "/etc/systemd/system/var-srv-knighted-data.mount")
    assert f"What={DATA_DEV}" in unit
    assert "Where=/var/srv/knighted/data" in unit
    assert "Type=xfs" in unit
    assert not any("fstab" in command for command in commands(ops)), commands(ops)
    assert any("systemctl enable --now var-srv-knighted-data.mount" in c for c in commands(ops))


def test_a_blank_device_is_formatted_and_a_used_one_is_not():
    formatted = [c for c in commands(deploy_ops("knighted")) if "mkfs.xfs" in c]
    assert formatted == [f"test -b {DATA_DEV} && sudo mkfs.xfs {DATA_DEV}"]
    # A world already on the volume is the normal redeploy: nothing touches it.
    reused = [
        command
        for command in commands(deploy_ops("knighted", blkid=f"DEVNAME={DATA_DEV}\nUUID=1234\nTYPE=xfs\n"))
        if "mkfs.xfs" in command
    ]
    assert reused == []


def test_a_device_holding_another_filesystem_is_refused_not_formatted():
    """Formatting over an ext4 device would destroy whatever is on it, so the deploy stops."""
    with pytest.raises(SystemExit) as refused:
        deploy_ops("knighted", blkid=f"DEVNAME={DATA_DEV}\nUUID=1234\nTYPE=ext4\n")
    assert "ext4" in str(refused.value) and "not xfs" in str(refused.value)


def test_a_world_still_on_the_os_disk_stops_the_deploy_before_the_mount():
    """Mounting an unused zvol over a non-empty /var/srv/<node>/data would hide that world."""
    ops = commands(deploy_ops("knighted"))
    guard = next(i for i, c in enumerate(ops) if "25-migrate-data.sh" in c)
    assert "mountpoint -q /var/srv/knighted/data" in ops[guard]
    assert ops[guard].index("mountpoint") < ops[guard].index("ls -A")
    unit = next(i for i, c in enumerate(ops) if "var-srv-knighted-data.mount" in c and "base64 -d" in c)
    mount = next(i for i, c in enumerate(ops) if "systemctl enable --now var-srv-knighted-data.mount" in c)
    # The unit is installed first (25-migrate-data.sh reads the device out of it) and the
    # guard runs before the mount can hide what it is guarding.
    assert unit < guard < mount


def test_the_mount_command_refuses_to_mount_over_a_world(tmp_path):
    """The guard above it is a separate op, so run the command this op actually emits and assert
    what it does with a real directory: a non-empty or unreadable data dir must exit non-zero
    without ever reaching systemctl. A check that only reads the emitted string cannot tell a
    refusal from `[ -n "$(ls -A …)" ]`, which reads an unreadable dir as an empty one."""
    mount_command = next(
        c for c in commands(deploy_ops("knighted"))
        if "systemctl enable --now var-srv-knighted-data.mount" in c
    )
    stubs, calls = tmp_path / "bin", tmp_path / "systemctl.log"
    stubs.mkdir()
    # mountpoint always says "not a mountpoint": every case below is the dangerous one.
    record = f'#!/bin/sh\necho "$*" >> "{calls}"\n'
    for name, body in (("systemctl", record), ("mountpoint", "#!/bin/sh\nexit 1\n")):
        (stubs / name).write_text(body)
        (stubs / name).chmod(0o755)
    env = {**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}"}

    def run(data_dir: Path):
        calls.unlink(missing_ok=True)
        command = mount_command.replace("/var/srv/knighted/data", str(data_dir))
        done = subprocess.run(["sh", "-c", command], env=env, capture_output=True, text=True)
        return done, (calls.read_text() if calls.exists() else "")

    empty = tmp_path / "empty"
    empty.mkdir()
    ok, called = run(empty)
    assert ok.returncode == 0, ok.stderr
    assert "enable --now var-srv-knighted-data.mount" in called, "the normal first mount must still happen"

    world = tmp_path / "world"
    world.mkdir()
    (world / "level.dat").write_text("a world on the OS disk")
    held, called = run(world)
    assert held.returncode != 0, "mounting here hides the world; the deploy must stop"
    assert "25-migrate-data.sh" in held.stdout + held.stderr
    assert called == "", f"systemctl ran over a live world: {called}"

    if os.geteuid() == 0:
        pytest.skip("root reads a 0o000 directory, so the unreadable case below is not a case")
    unreadable = tmp_path / "unreadable"
    unreadable.mkdir()
    (unreadable / "level.dat").write_text("a world in a dir this user cannot read")
    unreadable.chmod(0o000)
    try:
        blind, called = run(unreadable)
    finally:
        unreadable.chmod(0o755)
    assert blind.returncode != 0, "an unreadable data_dir must not read as an empty one"
    assert "cannot read" in blind.stdout + blind.stderr
    assert called == "", f"systemctl ran without looking: {called}"


def test_a_blank_device_is_formatted_before_the_unmigrated_world_guard():
    """The only order that protects a world: the zvol is formatted first, so the guard can
    refuse and 25-migrate-data.sh then finds a filesystem to mount. Formatted after the
    guard, the migration dies in `mount` with "wrong fs type, bad option, bad superblock"."""
    ops = commands(deploy_ops("knighted"))
    formatted = next(i for i, c in enumerate(ops) if "mkfs.xfs" in c)
    guard = next(i for i, c in enumerate(ops) if "25-migrate-data.sh" in c)
    assert formatted < guard, ops


def test_a_partition_table_with_no_filesystem_is_refused_not_formatted():
    """`blkid` reports PTTYPE but no TYPE for a partitioned device: in use, not blank."""
    blkid = f"DEVNAME={DATA_DEV}\nPTTYPE=gpt\nPTUUID=1234\n"
    with pytest.raises(SystemExit) as refused:
        deploy_ops("knighted", blkid=blkid)
    assert "partition-table" in str(refused.value) and "not xfs" in str(refused.value)


def test_the_fleet_lib_exists_before_anything_is_written_into_it():
    """The reboot window is the last block now, so its `mkdir -p /usr/local/lib/fleet` cannot
    be what creates the directory the plugin check writes verify-plugins.py into: `tee` into a
    missing directory fails a fresh node's first deploy."""
    ops = commands(deploy_ops("knighted"))
    mkdir = next(i for i, c in enumerate(ops) if "mkdir -p /usr/local/lib/fleet" in c)
    pushes = [i for i, c in enumerate(ops) if "/usr/local/lib/fleet" in c and "base64 -d" in c]
    assert pushes, ops
    assert mkdir < min(pushes), ops


def test_the_reboot_timer_is_the_last_thing_the_deploy_does():
    """`Persistent=true` with no stamp makes the first elapse due immediately, so a deploy
    that installed the timer before its firewall/verify steps could be rebooted mid-run."""
    ops = commands(deploy_ops("knighted"))
    enabled = next(i for i, c in enumerate(ops) if "enable --now fleet-reboot.timer" in c)
    assert enabled == len(ops) - 1, ops[enabled + 1 :]


def test_the_deploy_proves_the_gate_before_it_can_fire():
    """A gate that only ever runs from the timer is unproven until it reboots something."""
    ops = commands(deploy_ops("knighted"))
    dry = next(i for i, c in enumerate(ops) if "reboot-gate.py --dry-run" in c)
    enabled = next(i for i, c in enumerate(ops) if "enable --now fleet-reboot.timer" in c)
    assert dry < enabled, ops


def test_the_mounted_device_must_be_the_one_the_unit_names():
    """The unit file can be rewritten while the active mount stays on the old device: the
    deploy would report success and the node would come back on the wrong disk at next boot."""
    check = next(
        c for c in commands(deploy_ops("knighted")) if "findmnt -no SOURCE /var/srv/knighted/data" in c
    )
    assert f"readlink -f {DATA_DEV}" in check, check


def run_device_check(tmp_path, findmnt_source: str, unit_device_resolves_to: str):
    """Run the emitted findmnt check under bash, with the node's resolution faked.

    `findmnt -no SOURCE` prints what the kernel resolved — a `/dev/zd96`, not the by-id path
    the unit names — so a string comparison between the two fails on every healthy node.
    """
    check = next(
        c for c in commands(deploy_ops("knighted")) if "findmnt -no SOURCE /var/srv/knighted/data" in c
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "findmnt").write_text('#!/bin/sh\necho "$FINDMNT_SOURCE"\n')
    # `readlink -f <the unit's by-id path>` is the one the stub answers differently.
    (bin_dir / "readlink").write_text(
        '#!/bin/sh\ncase "$2" in */by-id/*) echo "$UNIT_RESOLVES_TO" ;; *) echo "$2" ;; esac\n'
    )
    (bin_dir / "mountpoint").write_text("#!/bin/sh\nexit 0\n")
    for script in bin_dir.iterdir():
        script.chmod(0o755)
    return subprocess.run(
        ["/bin/bash", "-c", check],
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "FINDMNT_SOURCE": findmnt_source,
            "UNIT_RESOLVES_TO": unit_device_resolves_to,
        },
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_a_kernel_resolved_source_is_the_same_device(tmp_path):
    """`/dev/zd96` vs `/dev/disk/by-id/…` is the same disk; comparing the strings would fail
    a healthy node's deploy fleet-wide (loudly, but for the wrong reason)."""
    result = run_device_check(tmp_path, "/dev/zd96", "/dev/zd96")
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_mount_from_another_device_is_still_refused(tmp_path):
    """Resolving both sides must not turn the check into a rubber stamp."""
    refused = run_device_check(tmp_path, "/dev/zd96", "/dev/zd97")
    assert refused.returncode != 0, refused.stdout
    assert "not the disk the unit names" in refused.stdout, refused.stdout


def test_the_panel_port_follows_the_image_in_both_directions():
    """3000/tcp is opened for an image that declares OPanel and taken back out for one that no
    longer does — lobby learned the second half the hard way when it moved off an OPanel image
    and the permanent rule stayed behind with nothing listening. Today only `neoforge` lacks
    the plugin (upstream builds no NeoForge jar for this MC), so it is the close case."""
    for node in ("lobby", "knighted", "survival"):
        cmds = commands(deploy_ops(node))
        assert any("--add-port=3000/tcp" in c for c in cmds), node
        assert not any("--remove-port=3000/tcp" in c for c in cmds), node

    neoforge = commands(deploy_ops("neoforge"))
    assert any("--remove-port=3000/tcp" in c for c in neoforge), neoforge
    assert not any("--add-port=3000/tcp" in c for c in neoforge), neoforge
    # Proved before it is removed, and a zone that never had the port is not a failed deploy.
    close = next(c for c in neoforge if "--remove-port=3000/tcp" in c)
    assert close.index("--query-port=3000/tcp") < close.index("--remove-port=3000/tcp"), close
    assert close.endswith("|| true"), close


def test_the_deploy_asserts_the_mount_is_active_before_it_starts_the_container():
    """Fix 4(b): the unit's ConditionPathIsMountPoint is the boot-time guard; this is the
    deploy-time one, and it names the failure instead of letting Paper create a new world."""
    ops = commands(deploy_ops("knighted"))
    asserted = next(i for i, c in enumerate(ops) if "is-active --quiet var-srv-knighted-data.mount" in c)
    started = next(i for i, c in enumerate(ops) if "--user start knighted.service" in c)
    assert asserted < started, ops
    assert "generate a new world" in ops[asserted]


def test_an_inactive_unit_reports_its_condition_and_the_mount_state_together():
    """`start` on a unit whose Condition* is unmet does not fail — it *skips*, and the deploy
    used to end green over a server that never started. So after the start, an inactive unit
    is a failure that hands the operator the condition and the mount state at once."""
    ops = commands(deploy_ops("knighted"))
    started = next(i for i, c in enumerate(ops) if "systemctl --user start knighted.service" in c)
    diagnosed = next(
        i for i, c in enumerate(ops) if "is-active --quiet knighted.service" in c and "Condition" in c
    )
    assert started < diagnosed, ops
    command = ops[diagnosed]
    assert "var-srv-knighted-data.mount" in command, command
    assert "mountpoint -q /var/srv/knighted/data" in command, command
    assert "journalctl --user -u knighted.service" in command, command
    assert command.rstrip().endswith("exit 1"), command


def test_the_pin_is_used_verbatim_when_no_by_id_entry_names_the_node():
    """A host zvol's guest name is slot-derived (`…HARDDISK_drive-scsi1`), which no
    node-name match can recognise: the operator's pin is what the mount unit must name."""
    slot = "scsi-0QEMU_QEMU_HARDDISK_drive-scsi1"
    pinned = deploy_ops(
        "knighted",
        pin_dev=f"/dev/disk/by-id/{slot}",
        by_id=f"scsi-0QEMU_QEMU_HARDDISK_drive-scsi0\n{slot}\n",
    )
    unit = pushed(pinned, "/etc/systemd/system/var-srv-knighted-data.mount")
    assert f"What=/dev/disk/by-id/{slot}" in unit, unit
    assert f"test -b /dev/disk/by-id/{slot} && sudo mkfs.xfs /dev/disk/by-id/{slot}" in commands(
        pinned
    )


def test_the_deploy_fails_when_the_volume_is_not_mounted():
    checks = [c for c in commands(deploy_ops("knighted")) if "is not a mountpoint" in c]
    assert checks, commands(deploy_ops("knighted"))
    assert f"mountpoint -q /var/srv/knighted/data" in checks[0]
    assert "exit 1" in checks[0]


# --- the proxy's front door ------------------------------------------------
#
# A node in PROXY_NODES runs with online-mode=false, so its logins are only as good as the
# secret the proxy signed them with. A node in that list whose secret cannot be read must not
# start at all: an offline-mode server with nothing in front of it and nothing checking its
# logins is the impersonation hole Velocity's security doc is about.


def test_a_proxied_node_gets_the_secret_and_the_online_mode_mirror():
    unit = pushed(deploy_ops("knighted", proxy_nodes=["knighted"]), "/knighted.container")
    assert "Environment=VELOCITY_SECRET=deadbeef" in unit, unit
    assert "Environment=PROXY_ONLINE_MODE=true" in unit


def test_the_online_mode_mirror_is_the_proxy_value_not_the_backends():
    """proxies.velocity.online-mode describes how *the proxy* authenticates players; the
    backend's own server.properties is the one that goes false."""
    unit = pushed(deploy_ops("knighted", proxy_nodes=["knighted"]), "/knighted.container")
    assert proxy_lib.proxy_online_mode() == "true"
    assert f"Environment=PROXY_ONLINE_MODE={proxy_lib.proxy_online_mode()}" in unit


def test_an_unproxied_node_is_left_exactly_as_it_is_today():
    ops = deploy_ops("knighted", proxy_nodes=[])
    unit = pushed(ops, "/knighted.container")
    assert "VELOCITY_SECRET" not in unit
    assert "PROXY_ONLINE_MODE" not in unit
    assert not any("VELOCITY_SECRET" in command for command in commands(ops))


def test_a_proxied_node_whose_secret_cannot_be_read_is_never_started():
    """Review Focus 1: the deploy fails, and the message names the proxy, the node that was
    not started, and the pin that put it in this position."""
    emitted: list = []
    with pytest.raises(SystemExit) as exc:
        deploy_ops("knighted", proxy_nodes=["knighted"], secret=None, collected=emitted)
    text = " ".join(str(arg) for arg in exc.value.args)
    assert "10.10.10.52" in text, text
    assert "knighted" in text and "not started" in text, text
    assert "PROXY_NODES" in text, text
    started = [kwargs["commands"] for _, kwargs in emitted if "start" in kwargs["commands"]]
    assert not [c for c in started if "systemctl --user start" in c], started


def _image_check_command(node: str) -> str:
    for kind, kwargs in deploy_ops(node):
        if kind == "shell" and "container is the image the unit names" in kwargs.get("name", ""):
            return kwargs["commands"]
    raise AssertionError("the deploy never compares the running container with the unit's image")


def _run_image_check(tmp_path, node: str, running: str) -> subprocess.CompletedProcess:
    """Run the emitted check with `podman` stubbed to report `running` as the container's image.

    This check is shell text whose whole point is quoting a shell judges — `${x%%:*}` against a
    `--format '{{.Image}}'` — so it is executed, not pattern-matched.
    """
    stub = tmp_path / "podman"
    stub.write_text('#!/bin/sh\n[ "$1" = ps ] && [ -n "$RUNNING_IMAGE" ] && echo "$RUNNING_IMAGE"\nexit 0\n')
    stub.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "RUNNING_IMAGE": running}
    return subprocess.run(
        ["bash", "-c", _image_check_command(node)], env=env, capture_output=True, text=True
    )


def test_switching_a_running_nodes_server_type_refuses_and_names_the_restart(tmp_path):
    """The lobby cutover: the unit names `pumpkin-fleet/lobby`, the running container is still the
    `papermc` image it pulled before the switch, and a green deploy here would leave a server of the
    old type serving players."""
    result = _run_image_check(tmp_path, "lobby", "ghcr.io/jcpowermac/pumpkin-fleet/papermc:stable")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "systemctl --user restart lobby.service" in result.stdout, result.stdout


def test_a_channel_tag_that_has_not_landed_yet_is_a_note_and_not_a_refusal(tmp_path):
    """Auto-update moves a running container onto the channel tag on its own; refusing here would
    make every promotion a manual bounce."""
    result = _run_image_check(
        tmp_path, "lobby", "ghcr.io/jcpowermac/pumpkin-fleet/lobby:stable-next"
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "auto-update" in result.stdout, result.stdout


def test_a_first_deploy_has_no_running_container_to_compare(tmp_path):
    result = _run_image_check(tmp_path, "lobby", "")
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "", result.stdout
