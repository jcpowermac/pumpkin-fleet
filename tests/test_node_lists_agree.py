"""Every place that lists the fleet's nodes has to agree, and nothing but this test checks it.

The node names live in six independent spellings — the node table, the pyinfra inventory, two shell
`NODES` arrays, a `case` pattern in the migration script, and `VMID_*`/`IP_*` in the pins — because a
shell script cannot import a Python dict. A rename that reaches some of them is the dangerous shape:
`20-create-nodes.sh` will happily destroy and recreate the node it still knows, `tasks/gameserver.py`
will refuse to deploy the one it does not, and `PROXY_TRY` can name a server that is no longer in
Velocity's `[servers]`, which refuses *every* login. So the sets are asserted equal, name for name, and
each failure says which two sources disagree.

The scripts' own usage strings are checked too: an operator told "this fleet: lobby plugins vanilla
neoforge" while the fleet says otherwise is told wrong by the one message written to recover them.
"""
import ast
import json
import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
FLEET = REPO / "scripts" / "fleet"
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(FLEET))
import nodes  # noqa: E402
import proxy  # noqa: E402
import render_quadlet  # noqa: E402

PINS = (REPO / "configs" / "pins.env").read_text()


def _inventory() -> list[str]:
    tree = ast.parse((REPO / "inventory" / "hosts.py").read_text())
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and getattr(stmt.targets[0], "id", "") == "game_nodes":
            return [entry[0] for entry in ast.literal_eval(stmt.value)]
    raise AssertionError("game_nodes not found in inventory/hosts.py")


def _script_nodes(script: Path) -> list[str]:
    """The `VMID_<X>:name[:IP_<X>]` entries of a fleet script's NODES array, with the pins they name."""
    found = re.findall(
        r'^\s*"\$\{(VMID_\w+)\}:(\w+)(?::\$\{(IP_\w+)\})?"', script.read_text(), re.M
    )
    assert found, f"{script.name}: no NODES entries of the form \"${{VMID_*}}:name[:${{IP_*}}]\""
    for vmid_var, name, ip_var in found:
        assert vmid_var == f"VMID_{name.upper()}", f"{script.name}: {name} reads {vmid_var}"
        if ip_var:
            assert ip_var == f"IP_{name.upper()}", f"{script.name}: {name} reads {ip_var}"
    return [name for _, name, _ in found]


def _migration_nodes() -> list[str]:
    text = (FLEET / "25-migrate-data.sh").read_text()
    match = re.search(r"^\s+([a-z]+(?:\|[a-z]+)+)\)\s*;;", text, re.M)
    assert match, "25-migrate-data.sh: no `case` line listing the nodes"
    return match.group(1).split("|")


def _fleet_strings() -> list[str]:
    """The node lists the scripts print at an operator: usage lines and refusal messages."""
    out = []
    for script in ("15-ensure-data-disks.sh", "20-create-nodes.sh", "25-migrate-data.sh"):
        text = (FLEET / script).read_text()
        for match in re.finditer(r"(?:this fleet|one of|in this list)[: ]+\(?([a-z]+(?: [a-z]+){1,})\)?", text):
            out.append((script, match.group(1).split()))
    assert out, "no script prints the fleet's node names — the guard below would check nothing"
    return out


def test_the_node_table_is_the_fleet():
    assert nodes.node_names() == ("lobby", "knighted", "survival", "neoforge")


_NODE_SOURCES = [
    ("inventory/hosts.py game_nodes", _inventory),
    ("scripts/fleet/proxy.py NODES", lambda: list(proxy.NODES)),
    ("scripts/fleet/15-ensure-data-disks.sh NODES", lambda: _script_nodes(FLEET / "15-ensure-data-disks.sh")),
    ("scripts/fleet/20-create-nodes.sh NODES", lambda: _script_nodes(FLEET / "20-create-nodes.sh")),
    ("scripts/fleet/25-migrate-data.sh case", _migration_nodes),
]


@pytest.mark.parametrize(
    "source,read_names", _NODE_SOURCES, ids=[source for source, _ in _NODE_SOURCES]
)
def test_every_node_list_names_the_same_nodes_in_the_same_order(source, read_names):
    assert read_names() == list(nodes.node_names()), f"{source} disagrees with scripts/fleet/nodes.py"


def test_the_proof_vm_is_not_one_of_the_fleet_vms():
    """`45-prove-release.sh` destroys VMID_PROVE on the way out, and the script's own guard reads
    these pins. If a rename or a renumber ever points VMID_PROVE at a game node, the proof run deletes
    a production VM — so the pins are checked here as well as in the script that trusts them."""
    prove_vmid, prove_ip = render_quadlet.pin("VMID_PROVE"), render_quadlet.pin("IP_PROVE")
    fleet = {render_quadlet.pin(f"VMID_{n.upper()}"): n for n in nodes.node_names()}
    assert prove_vmid not in fleet, f"VMID_PROVE={prove_vmid} is {fleet[prove_vmid]}"
    fleet_ips = {render_quadlet.pin(f"IP_{n.upper()}") for n in nodes.node_names()}
    assert prove_ip not in fleet_ips, f"IP_PROVE={prove_ip} is a fleet node's address"
    # And the proof VM has to be able to hold the biggest container the rig will boot in it.
    biggest = max(nodes.SERVER_TYPES[t].memory for t in set(nodes.NODE_TYPES.values()))
    limit_mb = int(biggest.rstrip("gG")) * 1024
    assert int(render_quadlet.pin("MEM_MB_PROVE")) > limit_mb, (
        f"MEM_MB_PROVE={render_quadlet.pin('MEM_MB_PROVE')} cannot hold the {biggest} container "
        f"the rig boots for the largest server type"
    )


def test_every_node_has_a_vmid_and_an_ip_pin():
    missing = [
        f"{prefix}_{name.upper()}"
        for name in nodes.node_names()
        for prefix in ("VMID", "IP")
        if not re.search(rf"^{prefix}_{name.upper()}=", PINS, re.M)
    ]
    assert not missing, f"configs/pins.env has no {missing}"


def test_the_pins_that_name_a_node_name_a_real_one():
    for key in ("PROXY_TRY",):
        value = render_quadlet.pin(key)
        assert value in nodes.NODE_TYPES, (
            f"{key}={value} is not a fleet node ({', '.join(nodes.node_names())}) — a stale name here"
            " sends every player to a server that does not exist"
        )
    stray = [n for n in render_quadlet.pin("PROXY_NODES").split() if n not in nodes.NODE_TYPES]
    assert not stray, f"PROXY_NODES names no such node: {stray}"


def test_the_manifest_is_exactly_the_fleet_plus_the_proxy():
    """`containers/images.json` is a node list too: one entry per server, each declaring the base
    it is built from. A node with no entry has an image CI never builds (the deploy fails on the
    pull); an entry with no node is bytes nobody deploys; a wrong `type` builds a Paper server and
    tags it `survival`."""
    entries = json.loads((REPO / "containers" / "images.json").read_text())
    servers = {e["name"]: e for e in entries}
    assert set(servers) == {*nodes.node_names(), "velocity"}, (
        f"servers not in the fleet: {set(servers) - {*nodes.node_names(), 'velocity'}}, "
        f"nodes with no image: {set(nodes.node_names()) - set(servers)}"
    )
    for name in nodes.node_names():
        assert servers[name].get("type") == nodes.type_for(name), (
            f"{name} declares type {servers[name].get('type')!r} but nodes.py says "
            f"{nodes.type_for(name)!r}"
        )
    # Every declared base is built by a server, and every base is a Dockerfile.
    for base in nodes.SERVER_TYPES:
        assert any(e.get("type") == base for e in entries), f"no server is built from {base}"
        assert (REPO / "containers" / base / "Dockerfile").is_file(), f"containers/{base}/Dockerfile"


def test_two_servers_of_one_base_agree_on_every_plugin_they_both_declare():
    """Each server declares its whole plugin set, so the shared pins are duplicated on purpose — and
    duplication is only safe while the bot keeps them equal and a human edit that breaks it fails.
    Two `fabric` servers running different `fabric-api` builds is precisely what the type exists to
    prevent, and nothing but this test notices."""
    entries = json.loads((REPO / "containers" / "images.json").read_text())
    by_base: dict[str, list[dict]] = {}
    for entry in entries:
        by_base.setdefault(entry.get("type", ""), []).append(entry)
    for base, group in by_base.items():
        if len(group) < 2:
            continue
        shared_args = {name: {e["name"]: (e.get("args") or {}).get(name) for e in group} for name in group[0].get("args", {})}
        drift = {k: v for k, v in shared_args.items() if len(set(v.values())) > 1}
        assert not drift, f"servers of base {base} disagree on their base args: {drift}"
        pins: dict[str, dict[str, tuple]] = {}
        for entry in group:
            for plugin in entry.get("plugins", []):
                pins.setdefault(plugin["name"], {})[entry["name"]] = (
                    plugin.get("version"),
                    plugin.get("url"),
                    plugin.get("install_as"),
                    plugin.get("sha256"),
                )
        shared = {p: v for p, v in pins.items() if len(v) > 1}
        drift = {p: v for p, v in shared.items() if len(set(v.values())) > 1}
        assert not drift, f"servers of base {base} declare the same plugin with different pins: {drift}"


def test_the_scripts_tell_the_operator_the_real_node_names():
    for script, listed in _fleet_strings():
        assert listed == list(nodes.node_names()), f"{script} prints {listed}"


def _pins() -> dict[str, str]:
    """`configs/pins.env` as data: `KEY=value`, ignoring comments and blank lines."""
    text = (REPO / "configs" / "pins.env").read_text()
    return {
        line.split("=", 1)[0]: line.split("=", 1)[1].split("#", 1)[0].strip()
        for line in text.splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    }


def test_every_nodes_container_fits_inside_its_vm():
    """Two numbers have to agree and nothing but this test compares them: the node table's container
    limits (`--memory`, `JAVA_MEMORY`) and the VM's RAM (`SPIKE_MEM_MB`, or a node's `MEM_MB_<NODE>`
    override, which is what `20-create-nodes.sh` creates it with).

    A `--memory` at or above the VM's RAM is not a limit but an OOM kill waiting for traffic: podman
    accepts it, the cgroup never intervenes, and the guest kernel picks the victim — measured on
    knighted, where a `Memory=4g` container on a 3.8 GiB VM meant an ad-hoc `podman run` had the
    *production* JVM killed (`start-limit-hit`, spike-notes §36). So the VM must be the container's
    ceiling plus a gigabyte, not equal to it: the guest needs the rest for metaspace, native buffers,
    page cache and its own services."""
    pins = _pins()
    default_mb = int(pins["SPIKE_MEM_MB"])
    for node in nodes.node_names():
        limits = nodes.limits_for(node)
        container_mb = int(limits.memory.rstrip("gG")) * 1024
        heap_mb = int(limits.java_memory.rstrip("gG")) * 1024
        vm_mb = int(pins.get(f"MEM_MB_{node.upper()}", default_mb))
        assert vm_mb - container_mb >= 1024, (
            f"{node}: a {limits.memory} container in a {vm_mb} MB VM leaves the cgroup ceiling nothing "
            f"to enforce before the guest OOM killer — which kills whatever it likes (spike-notes §36); "
            f"raise MEM_MB_{node.upper()} to at least {container_mb + 1024}"
        )
        assert vm_mb - heap_mb >= 1024, (
            f"{node}: a {limits.java_memory} JVM heap in a {vm_mb} MB VM leaves "
            f"{vm_mb - heap_mb} MB for metaspace, native buffers and the node's own services"
        )
