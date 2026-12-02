"""`systemctl --user start` on a running unit is a no-op — so what makes a unit change land?

`render_quadlet.start_command` is the answer, and it is tested by *running* the generated shell
against stub `systemctl`/`podman`, because the failure this replaced was invisible: adding nodes to
`PROXY_NODES` wrote `VELOCITY_SECRET` into three nodes' quadlet units, every deploy went green
(port open, plugins loaded), and none of the containers had ever seen the variable — so
`online-mode` stayed true and no backend was actually proxied (knighted, 2026-12-02).
"""

import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

import render_quadlet  # noqa: E402

UNIT = "/home/core/.config/containers/systemd/knighted.container"


def _run(tmp_path, unit_text, active="1", container_env="", container_mem=""):
    """Run the generated snippet with systemctl/podman stubbed; return (calls, stdout)."""
    stubs = tmp_path / "stubs"
    stubs.mkdir(exist_ok=True)
    calls = tmp_path / "calls"
    envfile = tmp_path / "container-env"
    envfile.write_text(container_env)
    (stubs / "systemctl").write_text(
        "#!/bin/sh\n"
        f'echo "systemctl $*" >> "{calls}"\n'
        'case "$*" in\n'
        "  *is-active*) [ \"$STUB_ACTIVE\" = 1 ] || exit 3 ;;\n"
        "esac\n"
    )
    (stubs / "podman").write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        '  inspect) case "$*" in\n'
        "    *HostConfig.Memory*) echo \"${STUB_MEM:-}\" ;;\n"
        f'    *) cat "{envfile}" ;;\n'
        "  esac ;;\n"
        "esac\n"
    )
    for f in stubs.iterdir():
        f.chmod(0o755)
    (tmp_path / "knighted.container").write_text(unit_text)

    result = subprocess.run
    out = result(
        ["sh", "-c", render_quadlet.start_command("knighted", str(tmp_path / "knighted.container"))],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PATH": f"{stubs}:{os.environ['PATH']}",
            "STUB_ACTIVE": active,
            "STUB_MEM": container_mem,
        },
        timeout=30,
    )
    assert out.returncode == 0, out.stderr
    log = calls.read_text() if calls.exists() else ""
    return log, out.stdout


def test_a_unit_change_restarts_the_running_container(tmp_path):
    unit = "[Container]\nImage=x\nEnvironment=EULA=true\nEnvironment=VELOCITY_SECRET=abc123\n"
    calls, stdout = _run(tmp_path, unit, container_env="EULA=true\nPATH=/usr/bin\n")
    assert "systemctl --user restart knighted.service" in calls, calls
    assert "systemctl --user start knighted.service" not in calls, calls
    assert "VELOCITY_SECRET changed" in stdout, stdout  # the operator has to see *which* key


def test_an_unchanged_unit_does_not_touch_a_live_server(tmp_path):
    unit = "[Container]\nImage=x\nEnvironment=EULA=true\nEnvironment=VELOCITY_SECRET=abc123\n"
    calls, _ = _run(tmp_path, unit, container_env="EULA=true\nVELOCITY_SECRET=abc123\nPATH=/usr/bin\n")
    assert "systemctl --user start knighted.service" in calls, calls
    assert "restart" not in calls, calls


def test_a_changed_value_counts_as_drift_not_just_a_missing_key(tmp_path):
    unit = "[Container]\nEnvironment=JAVA_MEMORY=2G\n"
    calls, stdout = _run(tmp_path, unit, container_env="JAVA_MEMORY=4G\n")
    assert "restart knighted.service" in calls, calls
    assert "JAVA_MEMORY changed" in stdout, stdout


def test_a_stopped_unit_is_started_without_inspecting_a_container(tmp_path):
    calls, _ = _run(tmp_path, "[Container]\nEnvironment=EULA=true\n", active="0", container_env="")
    assert "systemctl --user start knighted.service" in calls, calls
    assert "restart" not in calls, calls


def test_a_memory_limit_change_restarts_the_container(tmp_path):
    """A quadlet `Memory=` change reaches no container by itself, and that one is not cosmetic:
    `knighted` shipped with `Memory=4g` on a 3.8 GiB VM, so the cgroup never capped it and the guest
    kernel OOM-killed the production JVM instead (spike-notes §36)."""
    calls, out = _run(tmp_path, "[Container]\nMemory=6g\n", container_mem="4294967296")
    assert "systemctl --user restart knighted.service" in calls, calls
    assert "Memory= is 6g" in out, out


def test_a_matching_memory_limit_does_not_restart_the_server(tmp_path):
    calls, _ = _run(tmp_path, "[Container]\nMemory=6g\n", container_mem="6442450944")
    assert "systemctl --user start knighted.service" in calls, calls
    assert "restart" not in calls, calls


def test_a_megabyte_spelled_limit_is_compared_in_bytes(tmp_path):
    calls, _ = _run(tmp_path, "[Container]\nMemory=512m\n", container_mem="536870912")
    assert "restart" not in calls, calls
