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
import re
import shutil
import subprocess
import sys
import time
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
    (tmp_path / ".ssh").mkdir(exist_ok=True)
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


def _proof_rig(tmp_path, *, vm_exists: bool, config_text: str, proof_fails: bool, build_only: bool = False):
    """Run 45-prove-release.sh against a pve3 that is a shell script. The fake `ssh` joins its
    arguments and re-parses them locally (the only fake that can see the quoting bugs these scripts
    actually have), so the fake `qm` in PATH answers for the host."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)  # a test may build this env twice against one tmp_path
    log = tmp_path / "calls.log"
    log.write_text("")
    fakes = {
        "ssh": """#!/usr/bin/env bash
printf 'ssh %s\\n' "$*" >> "$FAKE_CALL_LOG"
shift
remote="$*"
case "$remote" in
  mkdir*|rm\\ -f*) exit 0 ;;                       # host plumbing, no bearing on the test
  *MemAvailable*) echo 20000; exit 0 ;;           # the host has room for the proof VM
  *rpm-ostree\\ status\\ --booted*) echo "$FAKE_BOOTED"; exit 0 ;;
esac
exec bash -c "$remote"
""",
        "pct": """#!/usr/bin/env bash
printf 'pct %s\\n' "$*" >> "$FAKE_CALL_LOG"
exec cat "$FAKE_LDAP_FILE"
""",
        # `status` answers for the VM the pins name as VMID_PROVE, and `config` answers with whatever
        # description the scenario gave it — the marker is the whole ownership test.
        "qm": """#!/usr/bin/env bash
printf 'qm %s\\n' "$*" >> "$FAKE_CALL_LOG"
if [ "$1" = status ]; then exit "$FAKE_QM_STATUS"; fi
if [ "$1" = config ]; then printf '%s\\n' "$FAKE_QM_CONFIG"; exit 0; fi
exit 0
""",
        # A proof run's own exit code is what the destroy trap is supposed to follow, so the rig itself
        # is the thing being made to fail here.
        "python3": """#!/usr/bin/env bash
printf 'python3 %s\\n' "$*" >> "$FAKE_CALL_LOG"
case "$*" in
  *prove-images.py*) if [ -n "${FAKE_PROOF_FAILS:-}" ]; then echo "FAIL ..." >&2; exit 1; fi; exit 0 ;;
esac
exec "$FAKE_REAL_PYTHON" "$@"
""",
        # The promote step asks ghcr for the index digest of the channel it just proved — the only digest
        # promote.sh accepts — so the fake registry answers a token exchange and a HEAD manifest. Without
        # this stub the test would ask the real ghcr.io what it is serving today.
        "curl": """#!/usr/bin/env bash
printf 'curl %s\\n' "$*" >> "$FAKE_CALL_LOG"
case "$*" in
  # Match the token *endpoint*: the HEAD request carries the bearer token in its own args.
  *"ghcr.io/token"*) echo '{"token":"faketoken"}' ;;
  *) printf 'HTTP/2 200\\r\\ndocker-content-digest: sha256:%s\\r\\n' "$FAKE_DIGEST" ;;
esac
exit 0
""",
        "scp": "#!/usr/bin/env bash\nexit 0\n",
        "envsubst": "#!/usr/bin/env bash\ncat\n",
        "butane": "#!/usr/bin/env bash\necho '{}'\n",
    }
    for name, body in fakes.items():
        stub = bin_dir / name
        stub.write_text(body)
        stub.chmod(0o755)

    # The create block refuses without the imported OS disk, and it names that disk by a path pinned in
    # configs/pins.env — a path the fake host resolves on *this* machine, since the fake ssh runs the
    # remote block locally. Standing the file in is honest (that is the real dependency), and it is only
    # removed if this test was the one that created it: the laptop may already hold the spike base.
    build = re.search(r"^FCOS_BUILD=(\S+)", (REPO / "configs" / "pins.env").read_text(), re.M).group(1)
    qcow2 = Path("/tmp") / f"ucore-spike-fcos-{build}.qcow2"
    made_qcow2 = not qcow2.exists()
    if made_qcow2:
        qcow2.write_text("a qcow2 the size of a sentence")
    (tmp_path / ".ssh").mkdir(exist_ok=True)
    (tmp_path / ".ssh" / "id_ed25519.pub").write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5 test@laptop\n")
    ldap = tmp_path / "ldap-user-password"
    ldap.write_text("binddn secrettoken\n")
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "FAKE_CALL_LOG": str(log),
        "FAKE_LDAP_FILE": str(ldap),
        "FAKE_REAL_PYTHON": sys.executable,
        "FAKE_QM_STATUS": "0" if vm_exists else "1",
        "FAKE_QM_CONFIG": config_text,
        "FAKE_BOOTED": "✓ ghcr.io/jcpowermac/pumpkin-os:stable",
        "FAKE_PROOF_FAILS": "1" if proof_fails else "",
        "FAKE_DIGEST": "0123456789abcdef" * 4,
        # A stub that misses its command would otherwise park in the boot poll for WAIT_MAX_SECS (25 min),
        # which reads as a hung CI runner rather than a broken fake.
        "WAIT_INTERVAL": "1",
        "WAIT_MAX_SECS": "30",
    }
    if build_only:
        return env, log
    result = subprocess.run(
        ["bash", "scripts/fleet/45-prove-release.sh"],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
    )
    if made_qcow2:
        qcow2.unlink(missing_ok=True)
    return result, log.read_text()


def test_the_proof_script_never_destroys_a_vm_it_did_not_create(tmp_path):
    """`qm destroy $VMID_PROVE --purge` is in this script's exit path, unconditional. The only thing
    between a mistyped VMID_PROVE and a deleted production VM is the `fleet-prove` description, so a VM
    without the marker has to stop the run before anything is created or destroyed."""
    result, calls = _proof_rig(tmp_path, vm_exists=True,
                               config_text="name: lobby\ndescription: production game node",
                               proof_fails=False)
    assert result.returncode != 0, result.stdout
    assert "not a proof VM" in result.stderr, result.stderr
    assert "description: production game node" in result.stderr, "the refusal has to name what it found"
    assert "destroy" not in calls, f"it destroyed a VM it did not create:\n{calls}"
    assert "create" not in calls, f"it built on top of someone else's VM:\n{calls}"


def test_a_proof_that_marks_its_vm_is_reused_and_then_destroyed_even_when_it_fails(tmp_path):
    """Two halves of the same promise: a marked VM is ours, so it may be reused instead of paying for
    another qcow2 import and rebase; and a run that fails halfway still deletes it, because a proof VM
    left running is a VM someone will mistake for a node."""
    result, calls = _proof_rig(
        tmp_path, vm_exists=True, config_text="description: fleet-prove", proof_fails=True
    )
    assert result.returncode != 0, "a failed proof must not exit 0"
    assert "NOTHING WAS PROMOTED" in result.stderr, result.stderr
    assert "reusing proof VM" in result.stdout, result.stdout
    assert "qm destroy 191 --purge" in calls, f"the proof VM survived a failed run:\n{calls}"
    assert "create" not in calls, f"it rebuilt a VM it could have reused:\n{calls}"


def test_keep_leaves_the_machine_up_and_default_destroys_it(tmp_path):
    """`--keep` is the only way a proof VM survives a run; the operator's rule is created → cycled →
    deleted, so destruction must be the default, not a flag."""
    kept, log = _proof_rig(tmp_path, vm_exists=True, config_text="description: fleet-prove",
                           proof_fails=False)
    assert "qm destroy 191" in log, kept.stdout + kept.stderr  # default: deleted
    assert "kept" not in kept.stdout

    kept_env, log_path = _proof_rig(tmp_path, vm_exists=True, config_text="description: fleet-prove",
                                     proof_fails=False, build_only=True)
    res = subprocess.run(["bash", "scripts/fleet/45-prove-release.sh", "--keep"], cwd=REPO,
                         env=kept_env, capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "qm destroy 191" not in log_path.read_text(), "a kept VM must stay up"
    assert "kept" in res.stdout and "10.10.10.98" in res.stdout, "it must say how to reach and remove it"


def test_a_second_run_refuses_while_one_holds_the_machine(tmp_path):
    """One run owns the proof VM, because every run destroys it on the way out."""
    # A VM that exists and carries the marker, so the run gets as far as the boot poll — where it parks,
    # holding the lock, while the second run tries to take the machine.
    env, log = _proof_rig(tmp_path, vm_exists=True, config_text="description: fleet-prove",
                          proof_fails=False, build_only=True)
    env["TMPDIR"] = str(tmp_path)  # the lock lives here, so parallel test workers do not share it
    env["WAIT_INTERVAL"] = "1"
    env["WAIT_MAX_SECS"] = "20"  # the first run gives up on its own, so the test cannot hang forever
    env["FAKE_BOOTED"] = "fedora:fedora/x86_64/coreos/stable"  # never the tag asked for: park the poll

    first_log = tmp_path / "first.log"
    with first_log.open("w") as log_file:
        first = subprocess.Popen(["bash", "scripts/fleet/45-prove-release.sh"], cwd=REPO, env=env,
                                 stdout=log_file, stderr=subprocess.STDOUT)
        try:
            for _ in range(120):
                if "not on" in first_log.read_text():
                    break
                time.sleep(0.25)
            else:
                pytest.fail(f"first run never reached the boot poll: {first_log.read_text()}")

            # The first run destroys the VM when it eventually gives up, so the shared call log cannot say
            # who destroyed it: point the second run at its own log.
            second_env = {**env, "FAKE_CALL_LOG": str(tmp_path / "second.log")}
            (tmp_path / "second.log").write_text("")
            second = subprocess.run(["bash", "scripts/fleet/45-prove-release.sh"], cwd=REPO,
                                     env=second_env, capture_output=True, text=True, timeout=120)
        finally:
            first.wait(timeout=120)

    assert second.returncode != 0
    assert "owns 191" in second.stderr
    refused_calls = (tmp_path / "second.log").read_text()
    assert "qm destroy" not in refused_calls, f"the refused run touched the VM: {refused_calls}"
    assert refused_calls.strip(), "the refused run should not even have asked pve3 anything"


def test_a_fresh_proof_vm_is_created_destroyed_and_reports_the_promote_step(tmp_path):
    result, calls = _proof_rig(tmp_path, vm_exists=False, config_text="", proof_fails=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "qm create 191" in calls and "qm destroy 191 --purge" in calls, calls
    assert "--description fleet-prove" in calls, "an unmarked proof VM is a VM nobody may delete"
    promote = "gh workflow run containers.yml -f image=lobby -f digest=sha256:" + "0123456789abcdef" * 4
    assert promote in result.stdout, result.stdout
    assert "<no digest" not in result.stdout, result.stdout
    assert "manifests/stable-next" in calls, "it must ask ghcr about the channel just proved, not :stable"
