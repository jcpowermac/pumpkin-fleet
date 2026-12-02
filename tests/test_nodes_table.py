"""The node table is the fleet's one answer to "what runs where".

Two ways this breaks silently. A node that names a type the fleet does not build would deploy an image
that does not exist and only fail on the pull, minutes into a node build. A node that names a type
spelled slightly differently (`Fabric`, `fabric-server`) gets a second, empty entry in `SERVER_TYPES`
with no limits at all, and a `ValueError` unpacking it — or worse, whatever the entry ends up holding.
So the table is asserted as data, and an unknown node has to raise by name.
"""
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts" / "fleet"))
import nodes  # noqa: E402


def test_the_fleet_table_names_four_nodes_in_proxy_order():
    assert nodes.node_names() == ("lobby", "knighted", "survival", "neoforge")


def test_each_node_names_the_server_type_it_runs():
    assert {n: nodes.type_for(n) for n in nodes.node_names()} == {
        "lobby": "fabric",
        "knighted": "papermc",
        "survival": "fabric",
        "neoforge": "neoforge",
    }


def test_limits_travel_with_the_server_type():
    assert nodes.limits_for("lobby") == nodes.limits_for("survival")
    assert nodes.limits_for("lobby") == ("fabric", "3g", "2G")
    assert nodes.limits_for("knighted") == ("papermc", "4g", "2G")
    assert nodes.limits_for("neoforge") == ("neoforge", "6g", "4G")


def test_every_declared_type_is_built_and_used():
    # An unused type is a Dockerfile nothing deploys; a used type with no entry fails on the pull.
    used = set(nodes.NODE_TYPES.values())
    assert used == set(nodes.SERVER_TYPES), f"declared but unused: {set(nodes.SERVER_TYPES) - used}"


def test_a_node_that_is_not_in_the_fleet_raises_naming_the_real_names():
    # Retired names are the failure to expect: `plugins` and `vanilla` still live in people's shells.
    for stale in ("plugins", "vanilla", "lobbyy", ""):
        with pytest.raises(KeyError) as excinfo:
            nodes.type_for(stale)
        assert "knighted" in str(excinfo.value)
        with pytest.raises(KeyError):
            nodes.limits_for(stale)
