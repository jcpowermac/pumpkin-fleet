"""tasks/proxy.py deploys the Velocity VM, and everything it must *not* do is world-disk work.

The same stub-pyinfra reason as tests/test_gameserver_deploy.py: only the operations the task
emits prove the deploy, so this executes the task against stub `pyinfra` modules and asserts on
what comes out. What is load-bearing here:

- the unit carries the whole topology as `Environment=` lines, so nothing hand-edits the proxy;
- `Memory=2g` and `JAVA_MEMORY=1G` together — Velocity's tuning doc says half the container's
  allocation, and a proxy that eats its own limit gets OOM-killed instead of shedding load;
- the forwarding secret is created in the container's uid space, before the container starts,
  and its value never reaches a command;
- the proxy has no data zvol, so its unit must carry no `ConditionPathIsMountPoint` (the unit
  would skip forever) and the task must do no device or mount work at all.
- the listen port is opened in the node's firewall, because a proxy only reachable from its
  own loopback is not a proxy.
"""
import base64
import re
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "scripts" / "fleet"))
import proxy as proxy_lib  # noqa: E402
import render_quadlet  # noqa: E402


def deploy_ops(node: str = "velocity", channel: str | None = None) -> list[tuple[str, dict]]:
    """The operations tasks/proxy.py emits, with pyinfra stubbed. `channel` overrides the
    channel pin, to prove the unit follows a channel tag and never `latest`."""
    ops: list[tuple[str, dict]] = []
    real_channel = render_quadlet.channel_for
    if channel is not None:
        render_quadlet.channel_for = lambda node: channel

    pyinfra = types.ModuleType("pyinfra")
    pyinfra.host = types.SimpleNamespace(
        name=node, data=types.SimpleNamespace(ssh_hostname="10.10.10.52")
    )
    facts = types.ModuleType("pyinfra.facts")
    operations = types.ModuleType("pyinfra.operations")
    files = types.ModuleType("pyinfra.operations.files")
    server = types.ModuleType("pyinfra.operations.server")
    files.directory = lambda **kwargs: ops.append(("directory", kwargs))
    server.shell = lambda **kwargs: ops.append(("shell", kwargs))
    operations.files, operations.server = files, server
    injected = {
        "pyinfra": pyinfra,
        "pyinfra.facts": facts,
        "pyinfra.operations": operations,
        "pyinfra.operations.files": files,
        "pyinfra.operations.server": server,
    }
    saved = {name: sys.modules.get(name) for name in injected}
    sys.modules.update(injected)
    try:
        path = REPO / "tasks" / "proxy.py"
        exec(compile(path.read_text(), str(path), "exec"), {"__file__": str(path)})
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
        render_quadlet.channel_for = real_channel
    return ops


def commands(ops) -> list[str]:
    return [kwargs["commands"] for kind, kwargs in ops if kind == "shell"]


def pushed(ops, fragment: str) -> str:
    """Decode the base64-to-tee payload written to a path containing `fragment`."""
    for command in commands(ops):
        if "base64 -d |" in command and fragment in command:
            payload = command.split("echo ", 1)[1].split(" ", 1)[0]
            return base64.b64decode(payload).decode()
    raise AssertionError(f"nothing was written to a path containing {fragment!r}")


def index_of(ops, needle: str) -> int:
    """Index of the first op whose command contains `needle`, so order is assertable."""
    for i, (_, kwargs) in enumerate(ops):
        if needle in kwargs.get("commands", ""):
            return i
    raise AssertionError(f"no op contains {needle!r}")


@pytest.fixture()
def ops():
    return deploy_ops()


def test_unit_follows_the_proxy_channel_and_carries_the_topology(ops):
    text = pushed(ops, "velocity.container")
    assert "Image=ghcr.io/jcpowermac/pumpkin-fleet/velocity:stable" in text
    assert "ContainerName=velocity" in text
    assert "Network=host" in text
    assert ":latest" not in text
    assert f"Environment=PROXY_BIND={proxy_lib.proxy_bind()}" in text
    servers = ",".join(f"{name}={addr}" for name, addr in proxy_lib.proxy_servers())
    assert f"Environment=PROXY_SERVERS={servers}" in text
    assert f"Environment=PROXY_TRY={proxy_lib.proxy_try()}" in text
    assert "Environment=PROXY_ONLINE_MODE=true" in text
    assert "Environment=PROXY_FORWARDING_MODE=modern" in text
    assert f"Volume={proxy_lib.PROXY_DATA_DIR}:/data:Z" in text


def test_the_canary_channel_reaches_the_proxy_too(ops):
    assert "velocity:stable-next" in pushed(deploy_ops(channel="stable-next"), "velocity.container")


def test_heap_is_half_the_container_limit(ops):
    """Velocity's tuning doc: never give a container's whole memory to the heap."""
    text = pushed(ops, "velocity.container")
    assert "Memory=2g" in text
    assert "Environment=JAVA_MEMORY=1G" in text


def test_the_secret_is_created_in_the_container_uid_space_before_the_container_starts(ops):
    """0600 on a file the proxy reads as its own uid 1000; a container that starts without it
    crash-loops on a message about a secret file, which looks like a proxy bug."""
    all_text = "\n".join(commands(ops))
    assert proxy_lib.ensure_secret_cmd() in all_text
    assert f"podman unshare chown 1000:1000 {proxy_lib.PROXY_SECRET_FILE}" in all_text
    assert index_of(ops, "openssl rand") < index_of(ops, "systemctl --user start velocity.service")


def test_nothing_ever_prints_the_secret(ops):
    all_text = "\n".join(commands(ops))
    assert not re.search(r"[0-9a-f]{32}", all_text), "a 32-hex secret value reached a command"
    assert f"cat {proxy_lib.PROXY_SECRET_FILE}" not in all_text
    assert f"tee {proxy_lib.PROXY_SECRET_FILE}" not in all_text


def test_the_unit_carries_no_mount_condition_and_the_task_does_no_disk_work(ops):
    """/srv/velocity/data is a plain directory on 205's OS disk by design (spec: no data zvol),
    so the game nodes' boot guard would skip this unit forever, and there is no device here to
    format, mount or refuse."""
    text = pushed(ops, "velocity.container")
    assert "ConditionPathIsMountPoint" not in text
    all_text = "\n".join(commands(ops))
    for needle in ("blkid", "/dev/disk/by-id", "scsi1", "mcdata", ".mount", "mkfs", "mountpoint"):
        assert needle not in all_text, f"{needle} is world-disk machinery"


def test_the_container_is_handed_to_the_unit_and_keeps_updating(ops):
    all_text = "\n".join(commands(ops))
    assert "podman image exists ghcr.io/jcpowermac/pumpkin-fleet/velocity:stable" in all_text
    assert render_quadlet.handover_command("velocity") in all_text
    assert "systemctl --user daemon-reload && systemctl --user start velocity.service" in all_text
    assert "systemctl --user enable --now podman-auto-update.timer" in all_text
    assert "loginctl enable-linger core" in all_text


def test_an_inactive_unit_is_reported_not_celebrated(ops):
    """`start` skips silently when a Condition* is unmet and never retries, so the active check
    is the only thing between a skipped proxy and a green deploy."""
    check = [c for c in commands(ops) if "is-active --quiet velocity.service" in c]
    assert check and "exit 1" in check[-1]


def test_the_proxy_answers_its_own_status_ping(ops):
    """The bind port is what the whole design hangs on: a proxy that came up on upstream's
    default 25565 is a container that looks healthy and forwards nothing."""
    ping = [c for c in commands(ops) if "mc-ping.py" in c]
    assert ping, "no status ping after start"
    assert "mc-ping.py 10.10.10.52 24587" in ping[-1]


def test_the_plugin_check_is_absent_by_name(ops):
    all_text = "\n".join(commands(ops))
    assert "expected-plugins" not in all_text
    assert "fleet-verify" not in all_text


def test_the_data_dir_belongs_to_the_container_uid(ops):
    """Without this the entrypoint cannot write velocity.toml, and the proxy dies on the first
    start with a permission error inside the container log."""
    all_text = "\n".join(commands(ops))
    assert f"podman unshare chown -R 1000:1000 {proxy_lib.PROXY_DATA_DIR}" in all_text
    assert any(
        kind == "directory" and kwargs["path"] == proxy_lib.PROXY_DATA_DIR for kind, kwargs in ops
    )


def test_the_listen_port_is_open_in_the_node_firewall(ops):
    """Every check this task runs happens *on* the node, where a closed firewalld is invisible:
    the proxy was `Done (0.62s)!` and answering on 127.0.0.1:24587 while a client on the LAN got
    `Connection refused`, because uCore's default zone opens only ssh and cockpit."""
    port = render_quadlet.pin("PROXY_PORT")
    rules = [c for c in commands(ops) if f"--add-port={port}/tcp --permanent" in c]
    assert rules, f"no firewalld rule opens {port}/tcp"
    assert "--reload" in rules[0], "a permanent rule without a reload does not open the port"
