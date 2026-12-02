"""scripts/fleet/proxy.py is the fleet's proxy topology, and every value in it is a pin.

The point of deriving it from configs/pins.env instead of spelling it out here is that a
node's address and the proxy's port cannot then disagree between the deploy that creates the
VM and the deploy that configures the proxy. The secret is the one value that is *not* a pin:
it is generated on the proxy, and these helpers only ever pass it around by path.
"""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "scripts" / "fleet"))
import proxy  # noqa: E402
import render_quadlet  # noqa: E402


def test_proxy_bind_is_the_pin_address_and_port():
    assert proxy.proxy_bind() == f"{render_quadlet.pin('PROXY_BIND')}:{render_quadlet.pin('PROXY_PORT')}"
    assert proxy.proxy_bind() == "0.0.0.0:24587"


def test_proxy_servers_names_every_game_node_on_the_backend_port():
    port = render_quadlet.pin("BACKEND_PORT")
    assert proxy.proxy_servers() == [
        ("lobby", f"10.10.10.54:{port}"),
        ("knighted", f"10.10.10.55:{port}"),
        ("survival", f"10.10.10.56:{port}"),
        ("neoforge", f"10.10.10.57:{port}"),
    ]


def test_proxy_try_names_a_declared_server_and_refuses_anything_else(monkeypatch):
    assert proxy.proxy_try() == "lobby"
    assert proxy.proxy_try() in [name for name, _ in proxy.proxy_servers()]
    monkeypatch.setattr(render_quadlet, "pin", lambda key: "nowhere" if key == "PROXY_TRY" else "")
    try:
        proxy.proxy_try()
    except SystemExit as exc:
        assert "nowhere" in str(exc) and "PROXY_TRY" in str(exc)
    else:
        raise AssertionError("a PROXY_TRY that names no [servers] entry was accepted")


def test_proxy_nodes_are_fleet_nodes_and_the_pin_may_be_empty(monkeypatch):
    """Which names the operator has cut over is not an invariant, so this asserts the invariants
    instead: every proxied node is a fleet node (it has a `VMID_<NAME>` pin) and no name is
    listed twice. A typo here is a backend that starts unproxied, or one the proxy cannot route to."""
    names = proxy.proxy_nodes()
    assert all(render_quadlet.pin(f"VMID_{n.upper()}") for n in names), names
    assert len(set(names)) == len(names), names
    monkeypatch.setattr(
        render_quadlet, "pin", lambda key: "knighted  survival" if key == "PROXY_NODES" else ""
    )
    assert proxy.proxy_nodes() == ["knighted", "survival"]
    monkeypatch.setattr(render_quadlet, "pin", lambda key: "")
    assert proxy.proxy_nodes() == []


def test_proxy_online_mode_is_the_one_value_both_sides_share():
    """velocity.toml's online-mode and each backend's proxies.velocity.online-mode are the
    same pin, because the forwarding doc says the backend must mirror *velocity's* value."""
    assert proxy.proxy_online_mode() == render_quadlet.pin("PROXY_ONLINE_MODE") == "true"


def test_ensure_secret_cmd_creates_it_without_printing_it():
    cmd = proxy.ensure_secret_cmd()
    assert proxy.PROXY_SECRET_FILE in cmd
    assert "umask 077" in cmd, "the secret must never exist in a group/world-readable state"
    assert "chmod 600" in cmd
    assert "echo" not in cmd, "printing the secret to stdout puts it in the deploy log"


class _Run:
    """Stands in for subprocess.run so the test needs no ssh."""

    def __init__(self, returncode, stdout=""):
        self.returncode, self.stdout = returncode, stdout

    def __call__(self, cmd, **kwargs):
        return _Run(self.returncode, self.stdout)


def test_fetch_secret_strips_the_value_and_fails_closed():
    calls = []

    def record(cmd, **kwargs):
        calls.append(cmd)
        return _Run(0, "deadbeef\n")

    assert proxy.fetch_secret("10.10.10.52", run=record) == "deadbeef"
    # The file is owned by the *container's* uid 1000 (0600), which host user `core` cannot
    # read directly; reading it through podman's own namespace is what keeps 0600 enough.
    assert "podman unshare cat " in " ".join(calls[0])
    assert proxy.PROXY_SECRET_FILE in " ".join(calls[0])

    good = _Run(0, "deadbeef\n")
    assert proxy.fetch_secret("10.10.10.52", run=good) == "deadbeef"
    for broken in (_Run(1, ""), _Run(0, "  \n")):
        try:
            proxy.fetch_secret("10.10.10.52", run=broken)
        except SystemExit as exc:
            assert "10.10.10.52" in str(exc), "the message must name IP_VELOCITY's value"
            assert "PROXY_NODES" in str(exc), "the message must name the way out"
        else:
            raise AssertionError(f"an unreadable secret was accepted: {broken.returncode}")
