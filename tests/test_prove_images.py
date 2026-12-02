"""`scripts/fleet/prove-images.py` proves the fleet's server images on real hardware.

It normally runs on the throwaway VM `45-prove-release.sh` creates, which has no server of its own;
it can also be pointed at a fleet node, which is where the interesting failure modes live. So this
covers both: it must refuse while people are playing, must put a node's own server back when an image
fails, must fail for the right reason (a crashed container, not a timeout), must prove the limits the
fleet actually deploys with rather than lighter ones that always pass, and must not touch a unit that
only exists on a node. The machine is a fake `run` that answers the ssh commands, and the assertions
are about which commands it saw.
"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "scripts" / "fleet"))
import nodes  # noqa: E402
import proxy as proxy_lib  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "prove_images", REPO / "scripts" / "fleet" / "prove-images.py"
)
prove_images = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(prove_images)

STATUS = {"description": "A Minecraft Server", "players": {"online": 0, "max": 20}}
IMAGES = json.loads((REPO / "containers" / "images.json").read_text())


class Node:
    """The machine the rig sshes into, as the commands it sends would answer.

    `players` is who is on the node's own server; `answers_poll` after how many polls the status
    ping starts answering (never, for a server that boots but never opens the port); `running`
    whether the container stays up; `final_state` what `podman ps -a` reports after `podman stop`.
    """

    def __init__(self, *, players=0, answers_poll=1, running=True, final_state="exited", stop_rc=0):
        self.calls: list[str] = []
        self.argv: list[list[str]] = []
        self.players = players
        self.answers_poll = answers_poll
        self.running = running
        self.final_state = final_state
        self.stop_rc = stop_rc
        self.polls = 0

    def __call__(self, argv, capture_output=False, text=False):
        remote = argv[-1]
        self.calls.append(remote)
        self.argv.append(list(argv))
        if "wc -l" in remote:  # one round trip: is the container still up, and what did it say?
            self.polls += 1
            ping = json.dumps(STATUS) if self.polls >= self.answers_poll else ""
            return self._done(remote, f"{'1' if self.running else '0'}\n{ping}")
        if "mc-ping.py" in remote:  # the pre-flight check on the node's own server
            ping = json.dumps({"players": {"online": self.players}}) if self.players else ""
            return self._done(remote, ping)
        if remote.startswith("podman ps -a"):
            return self._done(remote, self.final_state)
        if remote.startswith("podman logs"):
            return self._done(remote, "java.lang.OutOfMemoryError: Java heap space")
        if remote.startswith("podman stop"):
            return self._done(remote, "", self.stop_rc)
        return self._done(remote, "abcdef123456")

    @staticmethod
    def _done(argv, out, rc=0):
        return subprocess.CompletedProcess(argv, rc, out, "" if rc == 0 else "the node said no")

    def run_commands(self) -> list[str]:
        return [c for c in self.calls if c.startswith("podman run -d")]


def main(argv=(), node=None):
    """Run `main` against a fake node, and hand back (exit code, the node, what it printed)."""
    node = node or Node()
    out: list[str] = []
    code = prove_images.main(list(argv), run=node, log=out.append, sleep=lambda _s: None)
    return code, node, out


def test_the_rig_proves_every_server_in_the_manifest_and_nothing_else():
    proved = [e["name"] for e in prove_images.game_servers(IMAGES)]
    assert set(proved) == set(nodes.node_names()), "the rig proves the fleet's servers, no more"
    assert proxy_lib.PROXY_NAME not in proved
    # Every game type is proved by some server, so a type cannot reach `stable` unproven.
    assert {e["type"] for e in prove_images.game_servers(IMAGES)} == set(nodes.SERVER_TYPES)
    # An entry whose type is not a game type is not proved — the proxy has no world to generate.
    assert prove_images.game_servers([{"name": "velocity", "type": proxy_lib.PROXY_NAME}]) == []
    with pytest.raises(KeyError) as excinfo:
        nodes.limits_for_type(proxy_lib.PROXY_NAME)
    assert "game server type" in str(excinfo.value)


def test_each_server_is_booted_with_the_limits_its_type_deploys_with():
    code, node, _ = main()
    assert code == 0, _
    runs = node.run_commands()
    assert len(runs) == len(nodes.node_names()), runs
    paper = next(c for c in runs if "prove-knighted" in c)
    for fragment in (
        "--network host",
        "--memory 6g",
        "-e JAVA_MEMORY=4G",
        "-v prove-knighted:/data:Z",
        "--stop-timeout 60",
        f"{nodes.REGISTRY}/knighted:stable-next",
    ):
        assert fragment in paper, paper
    forge = next(c for c in runs if "prove-neoforge" in c)
    assert "--memory 6g" in forge and "-e JAVA_MEMORY=4G" in forge
    # A second fabric server is proved here too, on the canary, with fabric's limits.
    survival = next(c for c in runs if "prove-survival" in c)
    assert "--memory 5g" in survival and "-e JAVA_MEMORY=3G" in survival, survival


def test_the_proof_machine_has_no_server_of_its_own_to_stop():
    """The default machine is the throwaway proof VM: no quadlet unit, no world, nothing to restore.
    Stopping `prove.service` would fail the run on a machine that has never seen a deploy."""
    code, node, out = main()
    assert code == 0, out
    assert not any("systemctl --user" in c for c in node.calls), node.calls
    assert not any("prove.service" in line for line in out), out


def test_the_status_prober_is_carried_to_the_machine():
    """A proof VM has never been deployed to, so `/usr/local/lib/fleet` is not there. A rig that
    assumes the prober exists cannot tell a broken image from a missing file."""
    node = Node()
    main(node=node)
    assert any(c[0] == "scp" and prove_images.MC_PING in c[-1] for c in node.argv), node.argv


def test_a_server_with_players_in_it_is_never_stopped():
    node = Node(players=3)
    code, node, out = main(["--node", "knighted"], node=node)
    assert code == 1
    assert not node.run_commands(), "the rig booted containers on a node with players in it"
    assert not any("systemctl --user stop" in c for c in node.calls), node.calls
    assert any("hosting 3 player" in line for line in out), out


def test_a_container_that_died_is_a_crash_not_a_timeout_and_the_node_is_put_back():
    node = Node(running=False)
    code, node, out = main(["--node", "knighted"], node=node)
    assert code == 1
    assert any("left running" in line and "OutOfMemoryError" in line for line in out), out
    assert any("systemctl --user start knighted.service" in c for c in node.calls), node.calls


def test_a_server_that_never_answers_is_a_timeout_and_still_puts_the_node_back():
    code, node, out = main(["--node", "knighted"], node=Node(answers_poll=10_000))
    assert code == 1
    assert any("no status ping" in line for line in out), out
    assert any("systemctl --user start knighted.service" in c for c in node.calls)


def test_the_rig_asks_podman_for_the_containers_state_by_template():
    """`{{.State}}` is podman's Go template, and inside an f-string every brace has to be doubled
    again. A miscount asks for a template podman refuses (stderr, empty stdout), and the rig then
    reports a server that answered as `stopped as ''` — a fleet bug that is not one."""
    _code, node, _out = main()
    assert any("--format {{.State}}" in c for c in node.calls), node.calls


def test_a_stop_that_leaves_the_container_up_is_a_failure():
    # A server that ignores SIGTERM is losing world state on every auto-update, so a "clean" run
    # that stopped it some other way must not pass.
    code, _node, out = main(node=Node(final_state="running"))
    assert code == 1
    assert any("stopped as 'running'" in line for line in out), out


def test_a_successful_cycle_stops_every_container_cleanly_and_restores_the_node():
    code, node, out = main(["--node", "knighted"])
    assert code == 0, out
    for image in (e["name"] for e in prove_images.game_servers(IMAGES)):
        assert any(c == f"podman stop -t 60 prove-{image}" for c in node.calls), node.calls
    assert not any("FAIL" in line for line in out), out
    assert any("systemctl --user stop knighted.service" in c for c in node.calls)
    assert any("systemctl --user start knighted.service" in c for c in node.calls)


def test_dry_run_touches_nothing_and_says_what_it_would_do():
    node = Node()
    code, node, out = main(["--dry-run"], node=node)
    assert code == 0 and node.calls == []
    assert "would prove on prove (10.10.10.98)" in out[0], out
    assert "no fleet unit" in out[0], "the plan has to say there is nothing to stop"


def test_the_channel_defaults_to_the_unreleased_one_and_can_be_named():
    default = Node()
    main(node=default)
    assert all(":stable-next" in c for c in default.run_commands()), default.run_commands()
    promoted = Node()
    main(["--channel", "stable"], node=promoted)
    assert all(":stable" in c for c in promoted.run_commands()), promoted.run_commands()


def test_a_fleet_node_is_still_a_place_to_prove_on_and_its_unit_is_put_back():
    """The escape hatch the operator uses when the proof VM is not enough: a node, with its own
    server stopped for the duration and restored at the end."""
    node = Node()
    main(["--node", "lobby"], node=node)
    assert any("systemctl --user stop lobby.service" in c for c in node.calls), node.calls
    assert any("systemctl --user start lobby.service" in c for c in node.calls), node.calls


def test_a_machine_the_pins_do_not_have_refuses_before_touching_anything():
    node = Node()
    code, node, out = main(["--node", "plugins"], node=node)
    assert code == 2 and node.calls == []
    assert any("IP_PLUGINS" in line and "prove" in line for line in out), out
