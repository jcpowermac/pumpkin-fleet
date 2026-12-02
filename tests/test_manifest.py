"""containers/images.json is the plugin manifest every later task reads.

Contract being protected (docs/plan.md, fleet-plugin-gitops): an image is
`name`/`version`/`args`/`plugins`; a plugin declares `name`/`slug`/`source`/`mc`/
`install_as` and carries the `version`/`url`/`sha256` that scripts/resolve_plugins.py
resolved from that declaration. A hand-edited artifact field here is a pin the build
will not agree with.
"""
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parent.parent
IMAGES = {i["name"]: i for i in json.loads((REPO / "containers" / "images.json").read_text())}
SOURCES = {"hangar", "modrinth", "github", "manual"}
# The version rule, imported rather than restated: scripts/ci_gate.py is what rejects a merged
# manifest that breaks it, and a second spelling here is free to drift from that.
# scripts/ holds plain scripts, not a package; import it the way CI invokes it.
sys.path.insert(0, str(REPO / "scripts"))
import ci_gate  # noqa: E402

# What the resolver (Task 2) writes into every declared plugin.
HEX64 = re.compile(r"^[0-9a-f]{64}$")
ARTIFACT_HOSTS = {"hangar.papermc.io", "hangarcdn.papermc.io", "cdn.modrinth.com", "github.com"}


def _plugins():
    for image in IMAGES.values():
        for plugin in image.get("plugins", []):
            yield image["name"], plugin


def test_no_pumpkin_anywhere():
    for name, entry in IMAGES.items():
        assert "pumpkin" not in json.dumps(entry).lower(), name


def test_plugin_seed_shape():
    seen = 0
    for image_name, plugin in _plugins():
        seen += 1
        assert set(("name", "slug", "source", "mc", "install_as")) <= set(plugin), (image_name, plugin)
        assert plugin["source"] in SOURCES, (image_name, plugin)
        assert plugin["install_as"].endswith(".jar"), (image_name, plugin)
        assert isinstance(plugin["mc"], list) and all(isinstance(m, str) for m in plugin["mc"])
    assert seen, "no plugins declared at all"


def test_install_as_unique_per_image():
    for image_name, image in IMAGES.items():
        names = [p["install_as"] for p in image.get("plugins", [])]
        assert len(names) == len(set(names)), (image_name, names)


def test_a_declared_downgrade_says_why():
    """`"downgrade": "<why>"` is the manifest's only way to say "this version is lower on
    purpose" (ci_gate refuses every other backwards move), and ci_gate prints it on every CI
    run — a reason like "see above" would be shouted at a human and teach them nothing."""
    for image in IMAGES.values():
        if "downgrade" in image:
            reason = image["downgrade"].strip()
            assert len(reason) > 20, (image["name"], reason)
            assert image["name"] == "neoforge", "a new downgrade needs a ruling in the plan"


def test_every_entry_declares_a_base_that_is_built():
    """A manifest entry is a server, and its `type` is the base the workflow builds: the path in
    `containers/<type>/Dockerfile` and the server family whose version `args` pin. (That the entries
    are exactly the fleet's nodes is `tests/test_node_lists_agree.py`'s question, asked of every node
    list at once; this is the manifest's own shape.)"""
    for name, image in IMAGES.items():
        base = image.get("type")
        assert base, f"{name} declares no type, so the workflow has no Dockerfile to build it from"
        assert (REPO / "containers" / base / "Dockerfile").is_file(), f"{name}: containers/{base}/Dockerfile"


def test_plugin_images_carry_a_plugin_revision():
    """The invariant, not the current values. The versions are `resolve_plugins.py --bump`'s
    output to rewrite, and its PR runs no `pull_request` workflow (bump-plugins.yml), so an
    exact literal here goes red on merge, `build: needs: [tests]` skips the publish, and the
    bumped tag is never built — every later push stays red until a human edits the dict."""
    for name, image in IMAGES.items():
        version = image.get("version") or ""
        assert version, name
        if image.get("plugins"):
            assert ci_gate.REVISION.match(version), f"{name}:{version} ships plugins with no -pN"


def test_resolved_fields_present():
    for image_name, plugin in _plugins():
        assert HEX64.match(plugin["sha256"]), (image_name, plugin["name"])
        host = urlparse(plugin["url"]).hostname
        assert host in ARTIFACT_HOSTS, (image_name, plugin["name"], host)
        assert plugin["version"], (image_name, plugin["name"])


def test_the_panel_is_on_every_image_upstream_builds_for():
    """Every Minecraft server in the fleet is meant to carry OPanel, so it is declared wherever
    upstream publishes an artifact for that loader — and every place it is *not* declared has to
    carry an `excluded` entry saying why, because "the panel is missing on 204" otherwise reads
    as an oversight. `tasks/gameserver.py` opens 3000/tcp from this list, so a node that gains
    the plugin also gains its port, and one that lost it gets the port closed again."""
    declared = {name: {p["name"] for p in image.get("plugins", [])} for name, image in IMAGES.items()}
    for server, jar in (("knighted", "opanel-paper.jar"), ("lobby", "opanel-fabric.jar"),
                        ("survival", "opanel-fabric.jar")):
        assert declared[server] >= {"opanel"}, (server, sorted(declared[server]))
        # install_as names the loader, so a jar built for another loader can never land here.
        jars = [p["install_as"] for p in IMAGES[server]["plugins"] if p["name"] == "opanel"]
        assert jars == [jar], (server, jars)
    for name in ("neoforge", "velocity"):
        assert "opanel" not in declared[name], f"{name} has no OPanel artifact upstream"
        why = {e["name"]: e["_note"] for e in IMAGES[name].get("excluded", [])}
        assert "OPanel" in why and len(why["OPanel"]) > 60, f"{name}: the gap needs a real reason"


def test_excluded_plugins_stay_excluded():
    excluded = {name: {e["name"] for e in image.get("excluded", [])} for name, image in IMAGES.items()}
    assert excluded["knighted"] == {"EssentialsX", "Vault"}
    for name, image in IMAGES.items():
        assert not excluded[name] & {p["name"] for p in image.get("plugins", [])}, name


def test_plugin_declaring_images_bake_them():
    # CI passes PLUGIN_TRIPLETS to every image, so the manifest and the Dockerfile have
    # to agree: an image with declared plugins but no plugins stage would ignore the arg
    # and ship a server with none of them, and an image without plugins must not carry
    # the stage, because the stage refuses an empty arg.
    for name, image in IMAGES.items():
        dockerfile = (REPO / "containers" / image["type"] / "Dockerfile").read_text()
        if image.get("plugins"):
            assert "AS plugins" in dockerfile and "PLUGIN_TRIPLETS" in dockerfile, name
        else:
            assert "PLUGIN_TRIPLETS" not in dockerfile, name


def test_plugin_images_seed_their_bundled_jars():
    """Baking is half the job: the jars land in the image, but the server reads them from the
    volume, so an entrypoint that never calls `seed_plugins` ships a server with no plugins at
    all — and the image looks fine. Same stage/test pairing as `test_plugin_images_bake_them`."""
    for name, image in IMAGES.items():
        entrypoint = (REPO / "containers" / image["type"] / "entrypoint.sh")
        if image.get("plugins"):
            assert "seed_plugins" in entrypoint.read_text(), name


def test_plugins_stage_rejects_a_ragged_triplet_list():
    # The stage consumes `url install_as sha256` triples three at a time, so a hand-edited
    # install_as or sha256 leaves a ragged tail the loop silently drops: the image then
    # builds green with an empty plugin dir, which the seed reads as "ship nothing".
    for name, image in IMAGES.items():
        if image.get("plugins"):
            dockerfile = (REPO / "containers" / image["type"] / "Dockerfile").read_text()
            assert 'PLUGIN_TRIPLETS is not a list of triples' in dockerfile, name


VIA = {"ViaVersion", "ViaBackwards", "ViaRewind"}


def test_knighted_plugin_set_is_exact():
    assert {p["name"] for p in IMAGES["knighted"]["plugins"]} == {"LuckPerms", "opanel"}
    assert {p["install_as"] for p in IMAGES["knighted"]["plugins"]} == {
        "LuckPerms.jar", "opanel-paper.jar"}
    # Version translation belongs to the front door, once for the whole fleet: a backend that
    # carries it answers old-protocol clients *directly*, which is a second translation path to
    # keep in sync and a reason for a backend's plugin set to differ from its peers'.
    assert not {p["name"] for p in IMAGES["knighted"]["plugins"]} & VIA


def test_velocity_plugin_set_is_exact():
    """The proxy is where Via* lives. Declared in full rather than left to the resolver: Hangar
    calls ViaBackwards and ViaRewind *optional* dependencies of ViaVersion, which describes
    ViaVersion's packaging, not what this fleet wants loaded (older clients need ViaBackwards)."""
    assert {p["name"] for p in IMAGES["velocity"]["plugins"]} == VIA
    assert {p["install_as"] for p in IMAGES["velocity"]["plugins"]} == {
        "ViaVersion.jar", "ViaBackwards.jar", "ViaRewind.jar"}
    for plugin in IMAGES["velocity"]["plugins"]:
        # One Via jar serves both platforms — Hangar's PAPER and VELOCITY download entries are
        # the same file — so the manifest must not pretend there is a proxy-specific artifact.
        assert plugin["url"].count(".jar") == 1, plugin["name"]
        assert "/PAPER/" in plugin["url"] or "/VELOCITY/" in plugin["url"], plugin["name"]


def test_translation_is_declared_once_in_the_fleet():
    """Via* on a backend and on the proxy is the same translation done twice per packet, and the
    two pins drift independently. Exactly one image in the fleet may carry it: the proxy."""
    carriers = {name for name, image in IMAGES.items()
                if {p["name"] for p in image.get("plugins", [])} & VIA}
    assert carriers == {"velocity"}, carriers


def _mc_series(image: dict) -> str | None:
    """The Minecraft series this server's `args` pin, in the shape plugin `mc` lists spell it."""
    args = image.get("args") or {}
    if "FABRIC_MC" in args:
        return args["FABRIC_MC"]
    if "PAPER_VERSION" in args:
        return args["PAPER_VERSION"].split("-")[0]
    if "NEOFORGE_VERSION" in args:
        return ".".join(args["NEOFORGE_VERSION"].split(".")[:2])
    return None  # the proxy has no Minecraft version to be compatible with


def test_plugins_declare_mc_for_their_image():
    """A plugin's `mc` list is both what the resolver selects a build with and the record of what it
    supports, so it has to name the series of the server the plugin is baked into. The case that
    hurts is `neoforge`: moving `NEOFORGE_VERSION` past Proxy Compatible Forge's ceiling passes CI,
    pulls green and kills the node at mod construction with `NoSuchFieldError: ModConfig$Type COMMON`
    (spike-notes §20) — so the loader's series and PCF's `mc` are checked against each other here."""
    for name, image in IMAGES.items():
        series = _mc_series(image)
        if series is None:
            continue
        for plugin in image.get("plugins", []):
            assert series in plugin.get("mc", []), (
                f"{name} pins Minecraft {series}, but {plugin['name']} declares mc={plugin.get('mc')}"
            )
