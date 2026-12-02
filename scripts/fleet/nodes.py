"""The fleet's node table: a node names a *server type*, and the type names the image and its limits.

Two levels on purpose. `nodes.py` says what runs where; `containers/images.json` says what is in the
image; `configs/pins.env` says where it lives (VMID, IP, channel). A node is therefore never
associated with an image directly: `lobby` and `survival` are the same type, get the same image and the
same limits, and neither name appears in `containers/` at all. Adding a second server of a type the
fleet already runs is one line in `NODE_TYPES`.

Node order is load-bearing, not cosmetic: `scripts/fleet/proxy.py` writes Velocity's `[servers]` body in
this order, and `lobby` — first — is the server a player lands on.
"""
from typing import NamedTuple


# Where the fleet's images live. The deploys and the proof rig read it from here so they cannot
# point at different repositories while claiming to follow the same channel.
REGISTRY = "ghcr.io/jcpowermac/pumpkin-fleet"


class ServerType(NamedTuple):
    """`base` is the server family: `containers/<base>/Dockerfile`, and the base whose version the
    manifest entry pins. `memory` is the podman `--memory` limit and `java_memory` the `JAVA_MEMORY`
    the entrypoint gives the JVM. All three travel with the type, because what a server needs is a
    property of the software, not of the VM it happens to run on.

    Note what is *not* here: the image reference. A server's image is named for the server
    (`pumpkin-fleet/lobby`), so its plugin set is its own and the type stays a base, not a tag."""

    base: str
    memory: str
    java_memory: str


SERVER_TYPES = {
    "fabric": ServerType("fabric", "5g", "3G"),
    "neoforge": ServerType("neoforge", "6g", "4G"),
    "papermc": ServerType("papermc", "6g", "4G"),
}

# Name a type, never an image: the image is the node's own name in `containers/images.json`.
# Ordered: this is the proxy's backend order (see the module docstring).
NODE_TYPES = {
    "lobby": "fabric",
    "knighted": "papermc",
    "survival": "fabric",
    "neoforge": "neoforge",
}


def node_names() -> tuple[str, ...]:
    return tuple(NODE_TYPES)


def _known(node: str) -> str:
    if node not in NODE_TYPES:
        raise KeyError(f"{node!r} is not a fleet node (this fleet: {', '.join(node_names())})")
    return node


def type_for(node: str) -> str:
    """The server type of a node. Raises rather than defaulting: a typo here would silently deploy
    nothing, or the wrong thing, onto a VM."""
    return NODE_TYPES[_known(node)]


def limits_for(node: str) -> ServerType:
    """The base, limits and container type that node's server type needs."""
    return limits_for_type(type_for(node))


def limits_for_type(server_type: str) -> ServerType:
    """The same limits seen from a manifest entry, which declares a `type` rather than a node."""
    try:
        return SERVER_TYPES[server_type]
    except KeyError:
        raise KeyError(
            f"{server_type!r} is not a game server type ({', '.join(SERVER_TYPES)}) — "
            "a manifest entry with any other type is built but deployed by nothing"
        ) from None
