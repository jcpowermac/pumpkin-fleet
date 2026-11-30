"""scripts/fleet/*.sh run against live pve3, so they get checks a `bash -n` cannot give.

These scripts destroy VMs, import OS disks and write Ignition on the host. `shellcheck -x` is
what catches `$(...)` inside a single-quoted remote probe, an unquoted variable in a `qm destroy`
argument, or an assignment that silently became a command — the class of bug that only shows up
as something being deleted on pve3.

Three codes are excluded, and they are the fleet's design rather than sloppiness: every script
here builds a remote script locally. SC2029 (a variable expands on the client inside ssh args),
SC2016 (`${}` left unexpanded in single quotes, for envsubst filters and node-side probes) and
SC2087 (an unquoted `<<EOF`, so the heredoc is expanded on the laptop before pve3 ever sees it).
"""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = sorted((REPO / "scripts" / "fleet").glob("*.sh"))

# shellcheck ships as a dev dependency (`uv run shellcheck`) so CI runs the same check the
# laptop does; the skip is only for a machine that never ran `uv sync --group dev`.
needs_shellcheck = pytest.mark.skipif(
    shutil.which("shellcheck") is None, reason="shellcheck not installed"
)


@needs_shellcheck
@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_fleet_script_is_shellcheck_clean(script):
    result = subprocess.run(
        ["shellcheck", "-x", "-e", "SC2029,SC2016,SC2087", str(script)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"{script.name}:\n{result.stdout}"


def test_the_proxy_script_refuses_a_vm_that_already_exists_and_never_destroys_one(tmp_path):
    """`qm destroy 205 --purge` takes velocity.toml and the fleet's one forwarding secret with
    the OS disk, so this script's refusal is the only thing between a typo and a secret rotation
    across the fleet. A fake `ssh` runs the remote block locally against a fake `qm` that answers
    `status` as if the VMID were already taken."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"
    log.write_text("")
    fakes = {
        # A fake ssh that behaves like ssh: it joins its arguments with spaces and hands the
        # result to a shell on the far side. A fake that dispatches on argv instead cannot see
        # the class of bug these scripts actually have — `pct exec 150 -- cut -d' ' -f1,2 …`
        # arrives at pve3 as `cut -d -f1,2` because the laptop's shell ate the quotes, and only
        # a join-and-reparse fake fails on it.
        "ssh": """#!/usr/bin/env bash
printf 'ssh %s\\n' "$*" >> "$FAKE_CALL_LOG"
shift # the pve3 host
if [ "$#" -gt 0 ]; then
  case "$1" in
    bash | pct) exec bash -c "$(printf '%s ' "$@")" ;;
    *) exit 0 ;; # mkdir/scp: host plumbing, no bearing on what is under test
  esac
fi
""",
        # `status` says the VMID exists — the case under test. Everything else is recorded, so
        # the assertion below about `destroy` has something to look at.
        # `pct exec <ct> [--] cmd args...`, with CT 150's one file stood in for. Anything it
        # does not model is a command these scripts stopped sending.
        "pct": """#!/usr/bin/env bash
printf 'pct %s\\n' "$*" >> "$FAKE_CALL_LOG"
shift 2
if [ "${1:-}" = "--" ]; then shift; fi
if [ "${1:-}" != cat ]; then
  echo "fake pct: unhandled command: $*" >&2
  exit 1
fi
exec cat "$FAKE_LDAP_FILE"
""",
        "qm": """#!/usr/bin/env bash
printf 'qm %s\\n' "$*" >> "$FAKE_CALL_LOG"
if [ "$1" = status ]; then exit 0; fi
exit 0
""",
        "scp": "#!/usr/bin/env bash\nexit 0\n",
        "envsubst": "#!/usr/bin/env bash\ncat\n",
        "butane": "#!/usr/bin/env bash\necho '{}'\n",
    }
    for name, body in fakes.items():
        f = bin_dir / name
        f.write_text(body)
        f.chmod(0o755)

    # HOME, not CORE_SSH_PUB_KEY_FILE: configs/pins.env assigns that variable from $HOME, and
    # sourcing it overwrites whatever the caller passed.
    (tmp_path / ".ssh").mkdir()
    (tmp_path / ".ssh" / "id_ed25519.pub").write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5 test@laptop\n")
    # CT 150 holds the sssd bind credential as "<user> <pass>"; the create script refuses to
    # build a node that would join no domain, so the fake host has to answer for it.
    ldap = tmp_path / "ldap-user-password"
    ldap.write_text("binddn secrettoken\n")
    result = subprocess.run(
        ["bash", "scripts/fleet/30-create-proxy.sh"],
        cwd=REPO,
        env={
            **os.environ,
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "FAKE_CALL_LOG": str(log),
            "FAKE_LDAP_FILE": str(ldap),
        },
        capture_output=True,
        text=True,
    )
    calls = log.read_text()
    assert result.returncode != 0, f"it created a VM anyway:\n{result.stdout}{calls}"
    assert "already exists" in result.stderr, result.stderr
    assert "destroy" not in calls, f"the create script destroyed something:\n{calls}"
