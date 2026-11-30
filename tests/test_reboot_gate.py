"""scripts/fleet/reboot-gate.py decides whether the maintenance-window reboot may fire.

The gate is the only thing standing between an automatic OS update and a player's
world: a reboot while someone is connected rolls back the session, and the timer
fires on its own, unattended. So "there are players" must block. The deliberate
other half is that a server that is not answering does NOT block — an unreachable
server is not hosting players — which is a tradeoff, not an oversight (report §).
"""
import importlib.util
import json
import socket
import struct
import subprocess
import sys
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
GATE = REPO / "scripts" / "fleet" / "reboot-gate.py"
MC_PING = REPO / "scripts" / "mc-ping.py"

_spec = importlib.util.spec_from_file_location("reboot_gate", GATE)
reboot_gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(reboot_gate)

_ping_spec = importlib.util.spec_from_file_location("mc_ping", MC_PING)
mc_ping = importlib.util.module_from_spec(_ping_spec)
_ping_spec.loader.exec_module(mc_ping)


def varint(n: int) -> bytes:
    out = b""
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out += bytes([b | 0x80])
        else:
            return out + bytes([b])


def status_server(payload, raw=None):
    """A one-shot server speaking the status protocol, so mc-ping.py is exercised for real."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    def serve():
        conn, _ = listener.accept()
        with conn:
            conn.settimeout(5)
            seen = b""
            while not seen.endswith(b"\x01\x00"):  # handshake, then the status request
                chunk = conn.recv(4096)
                if not chunk:
                    return
                seen += chunk
            text = raw if raw is not None else json.dumps(payload).encode()
            conn.sendall(varint(len(varint(0) + varint(len(text)) + text)) + varint(0) + varint(len(text)) + text)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return port, listener


def ping_payload(payload) -> dict:
    port, listener = status_server(payload)
    try:
        out = subprocess.run(
            [sys.executable, "-I", str(MC_PING), "127.0.0.1", str(port)],
            capture_output=True,
            text=True,
            timeout=60,
        )
    finally:
        listener.close()
    assert out.returncode == 0, (out.returncode, out.stdout, out.stderr)
    return json.loads(out.stdout)


def test_online_players_block_the_reboot(capsys):
    assert reboot_gate.should_reboot({"players": {"online": 3, "max": 20}}) is False
    assert "skip: 3 players online" in capsys.readouterr().out


def test_empty_server_allows_the_reboot(capsys):
    assert reboot_gate.should_reboot({"players": {"online": 0, "max": 20}}) is True
    assert "reboot allowed" in capsys.readouterr().out


def test_unreachable_server_allows_the_reboot(capsys):
    assert reboot_gate.should_reboot(None) is True
    assert "not answering" in capsys.readouterr().out


def test_a_status_without_a_player_count_skips_the_reboot(capsys):
    """An unreachable server hosts nobody, but one that *answered* and hid its player
    count may well be hosting players: skip and say so. Raising here silently stopped
    every OS update reboot on the node, which is not the same thing as allowing it."""
    assert reboot_gate.should_reboot({"version": {"name": "Paper", "protocol": 777}}) is False
    assert reboot_gate.should_reboot({"players": None}) is False
    assert "no player count" in capsys.readouterr().out


def test_a_payload_with_players_but_no_description_or_version_still_blocks_the_reboot(capsys):
    """A status-rewriting plugin, a proxy or a version skew can answer with a partial
    payload. mc-ping.py used to KeyError on `description`/`version` before it ever looked at
    `players`, exit non-zero, and turn five players into "not answering" → reboot."""
    partial = {"players": {"online": 5, "max": 20}}
    printed = ping_payload(partial)
    assert printed["players"] == {"online": 5, "max": 20}
    assert printed["description"] is None and printed["version"] is None
    assert reboot_gate.should_reboot(printed) is False
    assert "skip: 5 players online" in capsys.readouterr().out


def test_a_payload_with_no_players_reports_null_and_skips(capsys):
    printed = ping_payload({"description": "a server", "version": {"name": "Paper"}})
    assert printed["players"] is None
    assert reboot_gate.should_reboot(printed) is False
    assert "no player count" in capsys.readouterr().out


def test_an_empty_server_still_allows_the_reboot_through_mc_ping(capsys):
    printed = ping_payload({"players": {"online": 0, "max": 20}, "version": {"name": "Paper"}})
    assert reboot_gate.should_reboot(printed) is True
    assert "reboot allowed" in capsys.readouterr().out


def ping_raw(payload, raw=None) -> subprocess.CompletedProcess:
    port, listener = status_server(payload, raw)
    try:
        return subprocess.run(
            [sys.executable, "-I", str(MC_PING), "127.0.0.1", str(port)],
            capture_output=True,
            text=True,
            timeout=60,
        )
    finally:
        listener.close()


def test_a_payload_that_is_not_a_json_object_is_unparseable_not_unreachable(capsys):
    """A status array (or any non-object JSON) made mc-ping raise AttributeError, exit 1, and
    read as "not answering" — which allows the reboot. It *did* answer, so it may well be the
    live server: the rule the two files share is that only silence allows a reboot."""
    out = ping_raw(["not", "an", "object"])
    assert out.returncode == reboot_gate.UNPARSEABLE, (out.returncode, out.stdout, out.stderr)
    assert "unparseable" in out.stderr.lower(), out.stderr
    # ...and what the gate does with that exit code: it answered, so do not reboot.
    assert reboot_gate.should_reboot({}) is False
    assert "no player count" in capsys.readouterr().out


def test_a_payload_that_is_not_valid_utf8_is_unparseable_not_unreachable():
    """json decodes the payload bytes, so an invalid-UTF-8 answer raised UnicodeDecodeError
    *before* json could call it malformed: exit 1, "not answering", reboot allowed. Same rule
    as the non-object payload above — an answer that cannot be read never allows a reboot."""
    out = ping_raw(None, raw=b'{"players": {"online": 4, "max": 20}}\xff')
    assert out.returncode == reboot_gate.UNPARSEABLE, (out.returncode, out.stdout, out.stderr)
    assert "unparseable" in out.stderr.lower(), out.stderr


def ping_response(action):
    """mc-ping against a server that runs `action(conn)` instead of answering — the framing
    failures a crash-looping JVM or a proxy mid-teardown produce, which no well-formed payload
    can reach."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    def serve():
        conn, _ = listener.accept()
        with conn:
            action(conn)

    threading.Thread(target=serve, daemon=True).start()
    try:
        return subprocess.run(
            [sys.executable, "-I", str(MC_PING), "127.0.0.1", str(port)],
            capture_output=True, text=True, timeout=60,
        )
    finally:
        listener.close()


def test_a_server_that_hangs_up_mid_answer_is_unparseable_not_unreachable():
    """The connection was accepted and bytes were on their way: that is an answer, and the rule
    the two files share is that only silence allows a reboot. Both framing failures used to
    traceback and exit 1, which the gate reads as "nobody is home"."""
    closed = ping_response(lambda conn: None)          # hang up without replying
    assert closed.returncode == reboot_gate.UNPARSEABLE, (closed.returncode, closed.stderr)

    # Whether mc-ping is still mid-write when the hang-up lands is a race, and until the sends
    # were handled it decided the exit code: on a CI runner the sendall raised, mc-ping traced
    # back and exited 1, and the gate read "nobody is home" for a proxy that was merely
    # restarting. Which side of the race a run lands on is not forceable from a subprocess test
    # (SO_LINGER below usually still lets the write into the kernel buffer), so what these cases
    # pin is the guarantee that made the race harmless: hang up at any point, including mid-
    # request, and the answer is UNPARSEABLE rather than unreachable.
    def abort(conn):
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))

    reset = ping_response(abort)
    assert reset.returncode == reboot_gate.UNPARSEABLE, (reset.returncode, reset.stderr)


def test_mc_ping_that_cannot_finish_asking_is_unparseable_not_unreachable(monkeypatch):
    """The race above, forced: a connection whose writes fail. Left uncaught, the OSError
    escapes main and Python exits 1, which is the code the gate takes as permission to reboot."""

    class HungUp:
        def settimeout(self, _timeout):
            pass

        def sendall(self, _data):
            raise ConnectionResetError(104, "Connection reset by peer")

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    monkeypatch.setattr(mc_ping.socket, "create_connection", lambda *_a, **_k: HungUp())
    monkeypatch.setattr(sys, "argv", ["mc-ping", "127.0.0.1", "25565"])
    with pytest.raises(SystemExit) as exc:
        mc_ping.main()
    assert exc.value.code == reboot_gate.UNPARSEABLE

    # A body whose length prefix promises more than it sends.
    short = ping_response(lambda conn: conn.sendall(varint(50) + b"short"))
    assert short.returncode == reboot_gate.UNPARSEABLE, (short.returncode, short.stderr)

    # A body that parses as a packet but stops before the JSON string's length varint.
    stub = ping_response(lambda conn: conn.sendall(varint(len(varint(0))) + varint(0)))
    assert stub.returncode == reboot_gate.UNPARSEABLE, (stub.returncode, stub.stderr)


def test_no_server_at_all_is_unreachable_not_unparseable():
    """The other side of the rule, and the one that must not drift: nothing answering stays a
    failure that is *not* exit 2, or every node with its game server down stops rebooting."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    listener.close()
    out = subprocess.run([sys.executable, "-I", str(MC_PING), "127.0.0.1", str(port)],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode not in (0, reboot_gate.UNPARSEABLE), (out.returncode, out.stderr)


def test_an_unparseable_answer_never_reaches_the_reboot(monkeypatch, tmp_path, capsys):
    """The gate's own path, not just should_reboot: mc-ping exiting 2 must not come back as
    the `None` that means "unreachable, reboot away"."""
    liar = tmp_path / "mc-ping.py"
    liar.write_text("import sys\nsys.exit(2)\n")
    monkeypatch.setattr(reboot_gate, "MC_PING", str(liar))
    assert reboot_gate.ping() == {}
    assert reboot_gate.should_reboot(reboot_gate.ping()) is False
    assert "no player count" in capsys.readouterr().out


def test_dry_run_prints_the_decision_and_does_not_reboot():
    """`--dry-run` is how the deploy proves the gate on a node without rebooting it."""
    out = subprocess.run(
        [sys.executable, str(GATE), "--dry-run"], capture_output=True, text=True, timeout=60
    )
    assert out.returncode == 0, out.stderr
    assert "reboot allowed" in out.stdout or "skip:" in out.stdout
    assert "systemctl" not in out.stdout


@pytest.mark.parametrize("flag", ["--dryrun", "-n", "--dry-run=true"])
def test_an_unknown_flag_exits_two_and_never_reboots(flag):
    """A near-miss of --dry-run must not fall through to `systemctl reboot`."""
    out = subprocess.run(
        [sys.executable, str(GATE), flag], capture_output=True, text=True, timeout=60
    )
    assert out.returncode == 2, (out.returncode, out.stdout, out.stderr)
    assert "reboot" not in out.stdout
