"""Resolver tests — every upstream answer comes from tests/fixtures/*.json, recorded
live with curl on 2026-11-26 and trimmed to the fields the parser reads.

The two seams a test replaces are `resolve_plugins.fetch_json` (API JSON) and
`resolve_plugins.sha256_of_url` (artifact download); nothing here touches the network.
"""
import dataclasses
import hashlib
import json
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

import pytest

REPO = Path(__file__).resolve().parent.parent
# scripts/ holds plain scripts, not a package; import it the way CI invokes it.
sys.path.insert(0, str(REPO / "scripts"))
import ci_gate  # noqa: E402
import resolve_plugins as rp  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


def _fixture(name):
    return json.loads((FIXTURES / name).read_text())


@pytest.fixture(autouse=True)
def _no_rate_limit_sleep(monkeypatch):
    """Hangar spacing (20 req / 5 s) is exercised by the live run, not by fixture tests."""
    monkeypatch.setattr(rp, "HANGAR_SLEEP", 0.0)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """No test reaches the internet. file:// stays open because sha256_of_url is tested
    against a local jar, and an artifact download is a seam every other test replaces."""
    real_urlopen = urllib.request.urlopen

    def guarded(request, *args, **kwargs):
        url = getattr(request, "full_url", request)
        if not url.startswith("file://"):
            raise AssertionError(f"test tried to fetch {url}")
        return real_urlopen(request, *args, **kwargs)

    monkeypatch.setattr(urllib.request, "urlopen", guarded)


def _fetch(responses):
    """Stand-in for fetch_json: first (URL substring, body) pair that matches wins."""

    def fetch(url):
        for needle, body in responses.items():
            if needle in url:
                return body
        raise AssertionError(f"test has no recorded response for {url}")

    return fetch


def _via_seed():
    return rp.Plugin(name="ViaVersion", slug="viaversion", source="hangar",
                     install_as="ViaVersion.jar", mc=["26.3"])


def _hangar_fetch():
    return _fetch({
        "projects/viaversion/versions": _fixture("hangar_viaversion.json"),
        "projects/12": _fixture("hangar_dep_projects.json")["12"],
        "projects/112": _fixture("hangar_dep_projects.json")["112"],
    })


# The fixture is the real Hangar answer for project=viaversion, platform=PAPER,
# platformVersion=26.3 without the channel filter: two Snapshots newer than one Release.
def test_hangar_picks_release_channel_and_compatible_build(monkeypatch):
    fx = _fixture("hangar_viaversion.json")
    monkeypatch.setattr(rp, "fetch_json", _hangar_fetch())
    releases = [v for v in fx["result"] if v["channel"]["name"] == "Release"]
    snapshots = [v for v in fx["result"] if v["channel"]["name"] != "Release"]
    assert len(releases) == 1 and len(snapshots) == 2
    # Sorting on date alone would pick a Snapshot: the Release is the oldest of the three.
    assert max(v["createdAt"] for v in snapshots) > releases[0]["createdAt"]

    p = rp.resolve_hangar(_via_seed(), "26.3")
    assert p.version == "5.12.3" == releases[0]["name"]
    assert p.sha256 == releases[0]["downloads"]["PAPER"]["fileInfo"]["sha256Hash"]
    assert p.url == releases[0]["downloads"]["PAPER"]["downloadUrl"]
    assert urlparse(p.url).hostname == "hangarcdn.papermc.io"
    # Seed fields survive resolution: a bump rewrites, it does not re-declare.
    assert (p.name, p.slug, p.source, p.install_as, p.mc) == (
        "ViaVersion", "viaversion", "hangar", "ViaVersion.jar", ["26.3"])


def test_hangar_reports_no_compatible_build(monkeypatch):
    # Verified live: Hangar answers with an empty result for a platformVersion the
    # project has no build for, so the resolver must report why instead of crashing.
    empty = {"pagination": {"count": 0}, "result": []}
    monkeypatch.setattr(rp, "fetch_json", _fetch({
        "platformVersion=26.3": empty,
        "projects/viaversion/versions": _fixture("hangar_viaversion.json"),
    }))
    with pytest.raises(rp.NoCandidate) as exc:
        rp.resolve_hangar(_via_seed(), "26.3")
    reason = str(exc.value)
    assert "26.3" in reason and "5.12.3" in reason


def test_hangar_dependency_closure(monkeypatch):
    monkeypatch.setattr(rp, "fetch_json", _hangar_fetch())
    p = rp.resolve_hangar(_via_seed(), "26.3")
    deps = rp.expand_deps(p)
    assert {d.slug for d in deps} == {"viabackwards", "viarewind"}
    assert all(d.source == "hangar" and d.mc == ["26.3"] for d in deps)
    # Hangar marks ViaVersion's deps optional; reported in `deps`, never installed.
    assert {d["slug"]: d["required"] for d in p.deps} == {"viabackwards": False, "viarewind": False}

    seed = {"name": "ViaVersion", "slug": "viaversion", "source": "hangar",
            "mc": ["26.3"], "install_as": "ViaVersion.jar"}
    image = {"name": "papermc", "version": "26.3-258-p1", "plugins": [dict(seed)]}
    plugins = rp.resolve_manifest(image)
    assert plugins[0]["deps"] == p.deps
    assert [q["install_as"] for q in plugins] == ["ViaVersion.jar"]  # optional deps not added


# Hangar answers pluginDependencies with projectIds; the slug must come from the project
# lookup so a dependency is the canonical project, never a search hit.
def test_hangar_dependency_slugs_come_from_the_project_lookup(monkeypatch):
    monkeypatch.setattr(rp, "fetch_json", _hangar_fetch())
    p = rp.resolve_hangar(_via_seed(), "26.3")
    assert {d["name"] for d in p.deps} == {"ViaBackwards", "ViaRewind"}
    assert {d["slug"] for d in p.deps} == {"viabackwards", "viarewind"}


def test_dependency_order_is_stable_across_runs(monkeypatch):
    """Hangar answers pluginDependencies in an unstable order (seen live: ViaRewind before
    ViaBackwards on one call, the other way on the next). An unsorted list makes an unchanged
    plugin set look like a change, so deps are recorded sorted by slug."""
    body = _synthetic_hangar(False)
    body["result"][0]["pluginDependencies"]["PAPER"] = [
        {"name": "ViaRewind", "projectId": 112, "required": False},
        {"name": "ViaBackwards", "projectId": 12, "required": False},
    ]
    monkeypatch.setattr(rp, "fetch_json", _fetch({
        "versions": body,
        "projects/12": _fixture("hangar_dep_projects.json")["12"],
        "projects/112": _fixture("hangar_dep_projects.json")["112"],
    }))
    seed = rp.Plugin(name="Foo", slug="foo", source="hangar", install_as="Foo.jar", mc=["26.3"])
    p = rp.resolve_hangar(seed, "26.3")
    assert [dep["slug"] for dep in p.deps] == ["viabackwards", "viarewind"]


def _synthetic_hangar(dep_required):
    """Minimal Hangar versions body with one required/optional dependency."""
    return {"pagination": {"count": 1}, "result": [{
        "name": "1.0", "createdAt": "2026-11-01T00:00:00Z", "channel": {"name": "Release"},
        "downloads": {"PAPER": {
            "downloadUrl": "https://hangarcdn.papermc.io/plugins/Foo/Foo/versions/1.0/PAPER/Foo-1.0.jar",
            "fileInfo": {"name": "Foo-1.0.jar", "sha256Hash": "a" * 64}}},
        "pluginDependencies": {"PAPER": [
            {"name": "ViaBackwards", "projectId": 12, "required": dep_required}]}}]}


def test_required_dependency_becomes_a_manifest_entry(monkeypatch):
    monkeypatch.setattr(rp, "fetch_json", _fetch({
        "versions": _synthetic_hangar(True),
        "projects/12": _fixture("hangar_dep_projects.json")["12"],
    }))
    seed = {"name": "Foo", "slug": "foo", "source": "hangar", "mc": ["26.3"], "install_as": "Foo.jar"}
    image = {"name": "papermc", "version": "26.3-258-p1", "plugins": [dict(seed)]}
    plugins = rp.resolve_manifest(image)
    assert [q["install_as"] for q in plugins] == ["Foo.jar", "viabackwards.jar"]
    dep = plugins[1]
    assert (dep["slug"], dep["source"], dep["version"], dep["mc"]) == ("viabackwards", "hangar", "1.0", ["26.3"])
    # A second required dep already declared is not added twice, and the closure terminates.
    again = rp.resolve_manifest(image)
    assert [q["install_as"] for q in again] == ["Foo.jar", "viabackwards.jar"]


def test_a_declared_dependency_is_never_added_again(monkeypatch):
    """The fleet declares ViaBackwards by hand (containers/images.json), and Hangar reports it as
    a *required* dependency of one of the manifest's own plugins: the closure must not re-add a
    plugin the manifest already names."""
    monkeypatch.setattr(rp, "fetch_json", _fetch({
        "projects/viaversion/versions": _fixture("hangar_viaversion.json"),
        "projects/viabackwards/versions": _synthetic_hangar(True),
        "projects/12": _fixture("hangar_dep_projects.json")["12"],
        "projects/112": _fixture("hangar_dep_projects.json")["112"],
    }))
    via = {"name": "ViaVersion", "slug": "viaversion", "source": "hangar", "mc": ["26.3"],
           "install_as": "ViaVersion.jar"}
    backwards = {"name": "ViaBackwards", "slug": "viabackwards", "source": "hangar",
                 "mc": ["26.3"], "install_as": "ViaBackwards.jar"}
    image = {"name": "papermc", "version": "26.3-258-p2", "plugins": [dict(via), dict(backwards)]}
    plugins = rp.resolve_manifest(image)
    assert [q["install_as"] for q in plugins] == ["ViaVersion.jar", "ViaBackwards.jar"]
    assert plugins[1]["version"] == "1.0", "resolved from its own slug, not via ViaVersion's deps"
    assert {d["slug"] for d in plugins[0]["deps"]} == {"viabackwards", "viarewind"}


def test_a_dependency_whose_jar_name_is_taken_is_never_added_again(monkeypatch):
    """FabricProxy-Lite requires fabric-api, and this fleet already ships fabric-api.jar built
    from the GitHub release rather than the Modrinth project. Deduping on the upstream slug
    alone does not recognise that, and the closure adds a second entry under the same
    `install_as` — two manifest entries fighting over one jar name in /opt/bundled-mods."""
    monkeypatch.setattr(rp, "fetch_json", _fetch({
        "project/fabricproxy-lite/version": _fixture("modrinth_fabricproxy_lite.json"),
        "project/P7dR8mSH": {"slug": "fabric-api", "title": "Fabric API"},
        "repos/FabricMC/fabric-api/releases": _fixture("github_fabric.json"),
    }))
    monkeypatch.setattr(rp, "sha256_of_url", lambda url, dest: "c" * 64)
    image = {"name": "fabric", "version": "26.3-0.20.1-p2", "plugins": [
        {"name": "fabric-api", "slug": "FabricMC/fabric-api", "source": "github", "mc": ["26.3"],
         "install_as": "fabric-api.jar"},
        {"name": "FabricProxy-Lite", "slug": "fabricproxy-lite", "source": "modrinth",
         "mc": ["26.3"], "install_as": "FabricProxy-Lite-2.12.0.jar"},
    ]}
    plugins = rp.resolve_manifest(image)
    assert [p["install_as"] for p in plugins] == ["fabric-api.jar", "FabricProxy-Lite-2.12.0.jar"]
    assert {d["slug"] for d in plugins[1]["deps"]} == {"fabric-api"}, "the dependency is still recorded"


def test_modrinth_filters_by_loader_and_game_version(monkeypatch):
    fx = _fixture("modrinth_luckperms.json")
    monkeypatch.setattr(rp, "fetch_json", _fetch({"project/luckperms/version": fx}))
    monkeypatch.setattr(rp, "sha256_of_url", lambda url, dest: "e" * 64)
    seed = rp.Plugin(name="LuckPerms", slug="luckperms", source="modrinth",
                     install_as="LuckPerms.jar", mc=["26.3"])

    paper = rp.resolve_modrinth(seed, "26.3", "paper")
    assert paper.version == "v5.5.71-bukkit"
    assert paper.url.endswith("/LuckPerms-Bukkit-5.5.71.jar")
    assert urlparse(paper.url).hostname == "cdn.modrinth.com"
    # The two newest builds in the fixture declare 26.3 but are NeoForge artifacts,
    # and the velocity build is the wrong loader too: all three must lose to 5.5.71-bukkit.
    assert [v["version_number"] for v in fx[:4]] == [
        "v5.5.87-neoforge", "v5.5.85-neoforge", "v5.5.85-fabric", "v5.5.71-velocity"]
    # The next bukkit-family build (5.5.53) stops at 26.2, so it is not a candidate.
    assert fx[9]["version_number"] == "v5.5.53-bukkit" and "26.3" not in fx[9]["game_versions"]

    fabric = rp.resolve_modrinth(seed, "26.3", "fabric")
    assert fabric.version == "v5.5.85-fabric"
    assert fabric.url.endswith("/LuckPerms-Fabric-5.5.85.jar")


def _synthetic_modrinth():
    """One plugin, two uploads: a newer beta and an older release. The release is the one a
    fleet installs and it requires another Modrinth project by id."""
    return [
        {"name": "Foo 2.0.0-beta.1", "version_number": "2.0.0-beta.1", "version_type": "beta",
         "loaders": ["fabric"], "game_versions": ["26.3"],
         "date_published": "2026-11-20T00:00:00Z", "dependencies": [],
         "files": [{"primary": True, "filename": "foo-2.0.0-beta.1.jar",
                    "url": "https://cdn.modrinth.com/data/foo/versions/beta/foo.jar"}]},
        {"name": "Foo 1.4.0", "version_number": "1.4.0", "version_type": "release",
         "loaders": ["fabric"], "game_versions": ["26.3"],
         "date_published": "2026-11-01T00:00:00Z",
         "dependencies": [
             {"version_id": None, "project_id": "P7dR8mSH", "file_name": None,
              "dependency_type": "required"},
             {"version_id": None, "project_id": "oPt10NaL", "file_name": None,
              "dependency_type": "optional"},
         ],
         "files": [{"primary": True, "filename": "foo-1.4.0.jar",
                    "url": "https://cdn.modrinth.com/data/foo/versions/1.4.0/foo-1.4.0.jar"}]},
    ]


def _modrinth_fetch():
    return _fetch({
        "project/foo/version": _synthetic_modrinth(),
        "project/P7dR8mSH": {"slug": "fabric-api", "title": "Fabric API"},
        "project/oPt10NaL": {"slug": "optional-thing", "title": "Optional Thing"},
        "project/fabric-api/version": [
            {"name": "Fabric API 0.167.0", "version_number": "0.167.0", "version_type": "release",
             "loaders": ["fabric"], "game_versions": ["26.3"],
             "date_published": "2026-10-01T00:00:00Z", "dependencies": [],
             "files": [{"primary": True, "filename": "fabric-api-0.167.0.jar",
                        "url": "https://cdn.modrinth.com/data/P7dR8mSH/versions/0.167.0/fabric-api.jar"}]},
        ],
    })


def test_modrinth_never_pins_a_beta_or_alpha(monkeypatch):
    """Modrinth publishes betas for a new patch before the release build; date order alone
    would pin one. The Hangar path drops Snapshots for the same reason, so this asymmetry was
    the intent all along."""
    monkeypatch.setattr(rp, "fetch_json", _modrinth_fetch())
    monkeypatch.setattr(rp, "sha256_of_url", lambda url, dest: "a" * 64)
    seed = rp.Plugin(name="Foo", slug="foo", source="modrinth", install_as="Foo.jar", mc=["26.3"])
    p = rp.resolve_modrinth(seed, "26.3", "fabric")
    assert p.version == "1.4.0", "the beta is newer but is not a release"
    assert "/1.4.0/" in p.url


def test_modrinth_dependency_closure(monkeypatch):
    """Spec §6 step 3: Modrinth `dependencies[].project_id` joins the closure like Hangar's
    `pluginDependencies[].projectId`. Required deps become entries; optional ones are recorded
    and not installed."""
    monkeypatch.setattr(rp, "fetch_json", _modrinth_fetch())
    monkeypatch.setattr(rp, "sha256_of_url", lambda url, dest: "a" * 64)
    seed = {"name": "Foo", "slug": "foo", "source": "modrinth", "mc": ["26.3"],
            "install_as": "Foo.jar"}
    image = {"name": "fabric", "version": "26.3-0.20.1-p1", "plugins": [dict(seed)]}
    plugins = rp.resolve_manifest(image)
    assert plugins[0]["deps"] == [
        {"slug": "fabric-api", "name": "Fabric API", "required": True},
        {"slug": "optional-thing", "name": "Optional Thing", "required": False},
    ]
    assert [q["install_as"] for q in plugins] == ["Foo.jar", "fabric-api.jar"]
    assert plugins[1]["slug"] == "fabric-api" and plugins[1]["source"] == "modrinth"
    assert plugins[1]["version"] == "0.167.0"


def test_a_non_github_pin_that_resolves_drops_its_stale_flag(monkeypatch, tmp_path, capsys):
    """`stale`/`note` are a statement about one run. A hangar or modrinth seed left flagged by
    an earlier week must lose both as soon as it resolves; only the github path computes them."""
    path = _papermc_only(monkeypatch, tmp_path)
    seed = {"name": "ViaVersion", "slug": "viaversion", "source": "hangar", "mc": ["26.3"],
            "install_as": "ViaVersion.jar", "stale": True,
            "note": "upstream has no 26.3 build this week"}
    path.write_text(json.dumps([{"name": "papermc", "version": "26.3-258-p1",
                                 "plugins": [dict(seed)]}], indent=2) + "\n")
    assert rp.main(["--dry-run"]) == 2
    assert "Staleness" not in capsys.readouterr().out
    assert rp.main(["--bump"]) == 0
    entry = json.loads(path.read_text())[0]["plugins"][0]
    assert "stale" not in entry and "note" not in entry


def test_only_rejects_an_image_that_is_not_in_the_manifest(monkeypatch, tmp_path):
    """A typo'd `--only paper` must not read as "the pins are current": exit 0 there is
    indistinguishable from a clean resolve."""
    path = tmp_path / "images.json"
    monkeypatch.setattr(rp, "MANIFEST", path)
    path.write_text(json.dumps(_manifest_with_via("26.3-258-p1"), indent=2) + "\n")
    with pytest.raises(SystemExit) as exc:
        rp.main(["--check", "--only", "paper"])
    assert exc.value.code != 0


def test_modrinth_computes_sha256_by_download(monkeypatch):
    fx = _fixture("modrinth_luckperms.json")
    monkeypatch.setattr(rp, "fetch_json", _fetch({"project/luckperms/version": fx}))
    downloaded = []
    monkeypatch.setattr(rp, "sha256_of_url", lambda url, dest: downloaded.append(url) or ("f" * 64))
    seed = rp.Plugin(name="LuckPerms", slug="luckperms", source="modrinth",
                     install_as="LuckPerms.jar", mc=["26.3"])
    p = rp.resolve_modrinth(seed, "26.3", "paper")
    # Modrinth publishes sha1/sha512 only and ADD --checksum wants sha256, so it is computed.
    assert p.sha256 == "f" * 64
    assert downloaded == [p.url]
    upstream = next(f["hashes"] for v in fx for f in v["files"] if f["primary"])
    assert p.sha256 not in upstream.values()


def test_sha256_of_url_downloads_to_dest_and_hashes(tmp_path):
    jar = tmp_path / "LuckPerms-Bukkit-5.5.71.jar"
    jar.write_bytes(b"plugin bytes")
    dest = tmp_path / "downloaded.jar"
    assert rp.sha256_of_url(jar.as_uri(), dest) == hashlib.sha256(b"plugin bytes").hexdigest()
    assert dest.read_bytes() == b"plugin bytes"


def test_modrinth_rejects_incompatible_upstream(monkeypatch):
    """EssentialsX: the newest release supports 26.1.2, the fleet pins Paper 26.3."""
    fx = _fixture("modrinth_essentialsx.json")
    monkeypatch.setattr(rp, "fetch_json", _fetch({"project/essentialsx/version": fx}))
    seed = {"name": "EssentialsX", "slug": "essentialsx", "source": "modrinth",
            "mc": ["26.3"], "install_as": "EssentialsX.jar"}
    plugin = rp.Plugin(**seed)
    with pytest.raises(rp.NoCandidate) as exc:
        rp.resolve_modrinth(plugin, "26.3", "paper")
    reason = str(exc.value)
    assert "2.22.0" in reason and "26.1.2" in reason and "26.3" in reason
    assert fx[0]["version_number"] == "2.22.0" and "26.3" not in fx[0]["game_versions"]

    image = {"name": "papermc", "version": "26.3-258-p1", "plugins": [dict(seed)]}
    problems = []
    plugins = rp.resolve_manifest(image, problems)
    assert plugins == [seed], "an incompatible plugin must leave the manifest entry untouched"
    assert problems and "EssentialsX" in problems[0]


def test_modrinth_picks_the_fabric_forwarding_mod_over_a_velocity_build(monkeypatch):
    """FabricProxy-Lite is the mod that gives a Fabric node Velocity's modern forwarding, and
    the same project name exists on the proxy side of the connection: a `velocity`-loader build
    would sit in mods/ and load nothing."""
    fx = _fixture("modrinth_fabricproxy_lite.json")
    # The recorded response carries no velocity-loader build, so the decoy the loader filter has
    # to reject is the newest entry with its loader swapped and a later date.
    decoy = dict(fx[0], version_number="v9.9.9-velocity", loaders=["velocity"],
                 date_published="2027-01-01T00:00:00Z")
    monkeypatch.setattr(rp, "fetch_json", _fetch({
        "project/fabricproxy-lite/version": [decoy] + fx,
        # Upstream declares fabric-api a required dependency; the closure looks the project up.
        "project/P7dR8mSH": {"slug": "fabric-api", "title": "Fabric API"},
    }))
    monkeypatch.setattr(rp, "sha256_of_url", lambda url, dest: "f" * 64)
    seed = rp.Plugin(name="FabricProxy-Lite", slug="fabricproxy-lite", source="modrinth",
                     install_as="FabricProxy-Lite-2.12.0.jar", mc=["26.3"])

    resolved = rp.resolve_modrinth(seed, "26.3", "fabric")
    assert resolved.version == "v2.12.0"
    assert resolved.url.endswith("/FabricProxy-Lite-2.12.0.jar")
    assert fx[0]["version_number"] == "v2.12.0" and "26.3" in fx[0]["game_versions"]


def test_modrinth_picks_the_neoforge_forwarding_mod_and_refuses_the_next_mc_series(monkeypatch):
    """Proxy Compatible Forge is the only forwarding mod for NeoForge, and its newest build
    stops at MC 26.2. That ceiling is why the neoforge image's loader sits at 26.2.0.95, and
    this is the resolver refusing a loader bumped past it."""
    fx = _fixture("modrinth_proxy_compatible_forge.json")
    # Same project, forge-only: the neoforge node must not pick it.
    decoy = dict(fx[0], version_number="2.0.0-forge", loaders=["forge"],
                 date_published="2027-01-01T00:00:00Z")
    monkeypatch.setattr(rp, "fetch_json", _fetch({
        "project/proxy-compatible-forge/version": [decoy] + fx,
        # PCF's four optional upstream dependencies (all of them mods it can work without) are
        # still looked up, because `_modrinth_deps` records their canonical slugs.
        "project/Rq1qQAvX": {"slug": "cloth-config", "title": "Cloth Config API"},
        "project/6a16628x": {"slug": "mod-menu", "title": "Mod Menu"},
        "project/ghjoiQAl": {"slug": "forge-config-api-port", "title": "Forge Config API Port"},
        "project/G1ckZuWK": {"slug": "neochat", "title": "NeoChat"},
    }))
    monkeypatch.setattr(rp, "sha256_of_url", lambda url, dest: "e" * 64)
    seed = rp.Plugin(name="ProxyCompatibleForge", slug="proxy-compatible-forge",
                     source="modrinth", install_as="proxy-compatible-forge-1.3.1.jar",
                     mc=["26.2"])

    resolved = rp.resolve_modrinth(seed, "26.2", "neoforge")
    assert resolved.version == "1.3.1"
    assert resolved.url.endswith("/proxy-compatible-forge-1.3.1.jar")
    assert fx[0]["version_number"] == "1.3.1" and "26.2" in fx[0]["game_versions"]

    with pytest.raises(rp.NoCandidate) as exc:
        rp.resolve_modrinth(
            rp.Plugin(name="ProxyCompatibleForge", slug="proxy-compatible-forge",
                      source="modrinth", install_as="proxy-compatible-forge-1.3.1.jar",
                      mc=["26.3"]),
            "26.3", "neoforge")
    assert "26.3" in str(exc.value) and "26.2" in str(exc.value)


def test_manual_never_upgrades_but_reverifies(monkeypatch):
    seed = {"name": "Vault", "slug": "MilkBowl/Vault", "source": "manual", "mc": ["26.3"],
            "install_as": "Vault.jar", "version": "1.7.3",
            "url": "https://github.com/MilkBowl/Vault/releases/download/1.7.3/Vault.jar",
            "sha256": "ab" * 32}
    image = {"name": "papermc", "version": "26.3-258-p1", "plugins": [dict(seed)]}
    # A resolved entry always carries its dependency list, even when upstream declares none.
    resolved = dict(seed, deps=[])
    asked = []
    monkeypatch.setattr(rp, "fetch_json", lambda url: asked.append(url) or {})
    monkeypatch.setattr(rp, "sha256_of_url", lambda url, dest: seed["sha256"])
    assert rp.resolve_manifest(image) == [resolved]
    assert asked == [], "a manual entry must not ask upstream for a newer version"

    monkeypatch.setattr(rp, "sha256_of_url", lambda url, dest: "cd" * 32)
    problems = []
    plugins = rp.resolve_manifest(image, problems)
    assert plugins == [seed], "a mismatch is reported, never rewritten: the entry stays as committed"
    assert problems and "mismatch" in problems[0]


def test_github_prefers_the_asset_for_the_loader_and_pinned_mc(monkeypatch):
    monkeypatch.setattr(rp, "sha256_of_url", lambda url, dest: "e" * 64)
    monkeypatch.setattr(rp, "fetch_json", _fetch({"repos/FabricMC/fabric": _fixture("github_fabric.json")}))
    seed = rp.Plugin(name="fabric-api", slug="FabricMC/fabric", source="github",
                     install_as="fabric-api.jar", mc=["26.3"])
    p = rp.resolve_github(seed, "fabric")
    assert p.version == "0.167.0+26.3"
    assert p.url.endswith("fabric-api-0.167.0%2B26.3.jar")
    assert urlparse(p.url).hostname == "github.com"
    assert not p.stale

    # OPanel ships one jar per loader and names the MC *minimum* it runs on: the newest fabric build
    # floors at 26.1 and installs on this fleet's 26.3. That is compatibility, not staleness, and it
    # is the claim the resolver used to get backwards.
    monkeypatch.setattr(rp, "fetch_json", _fetch({"repos/opanel-mc/opanel": _fixture("github_opanel.json")}))
    mod = rp.Plugin(name="opanel", slug="opanel-mc/opanel", source="github",
                    install_as="opanel-fabric.jar", mc=["26.3"])
    o = rp.resolve_github(mod, "fabric")
    assert o.url.endswith("/opanel-fabric-26.1-build-2.2.11.jar")
    assert not o.stale and not o.note, "a minimum below the pinned MC is not staleness"


def test_github_refuses_an_asset_that_demands_a_newer_mc_than_the_node_runs(monkeypatch):
    """The dangerous direction of the same bug: `max()` over the MC in the name preferred the highest
    floor, so a server pinned below what upstream now ships would have been handed a jar for a newer
    Minecraft — which a node discovers by refusing to start. It is a refusal instead."""
    monkeypatch.setattr(rp, "sha256_of_url", lambda url, dest: "e" * 64)
    monkeypatch.setattr(rp, "fetch_json",
                        _fetch({"repos/opanel-mc/opanel": _fixture("github_opanel_2_2_12.json")}))
    old = rp.Plugin(name="opanel", slug="opanel-mc/opanel", source="github",
                    install_as="opanel-fabric.jar", mc=["1.18"])
    with pytest.raises(rp.NoCandidate) as refused:
        rp.resolve_github(old, "fabric")
    assert "requires MC >=" in str(refused.value) and "1.18" in str(refused.value)


def _manifest_with_via(version, sha="b" * 64):
    return [{"name": "papermc", "version": version, "plugins": [
        {"name": "ViaVersion", "slug": "viaversion", "source": "hangar", "mc": ["26.3"],
         "install_as": "ViaVersion.jar", "version": "5.12.2",
         "url": "https://hangarcdn.papermc.io/plugins/ViaVersion/ViaVersion/versions/5.12.2/PAPER/ViaVersion-5.12.2.jar",
         "sha256": sha, "deps": []}]}]


def _papermc_only(monkeypatch, tmp_path):
    path = tmp_path / "images.json"
    monkeypatch.setattr(rp, "MANIFEST", path)
    monkeypatch.setattr(rp, "fetch_json", _hangar_fetch())
    return path


def test_github_headers_go_to_github_only(monkeypatch):
    """The header decision is made on the parsed host: a URL that merely mentions
    api.github.com in a query string is not GitHub, and should not get its content type."""
    assert rp._headers("https://api.github.com/repos/x/releases")["Accept"]
    assert "Accept" not in rp._headers("https://example.invalid/?x=api.github.com")
    assert rp._headers("https://cdn.modrinth.com/a.jar")["User-Agent"] == rp.USER_AGENT


def test_bump_rewrites_p_revision(monkeypatch, tmp_path):
    path = _papermc_only(monkeypatch, tmp_path)
    seed_manifest = _manifest_with_via("26.3-258-p1")
    path.write_text(json.dumps(seed_manifest, indent=2) + "\n")
    assert rp.main(["--bump"]) == 0
    out = json.loads(path.read_text())
    assert out[0]["version"] == "26.3-258-p2", "a changed plugin version must move the plugin revision"
    assert out[0]["plugins"][0]["version"] == "5.12.3"
    assert out[0]["plugins"][0]["sha256"] == (
        "8dec6b62c7ec4f355e59175fc8eaeb825719ae8d308723617097dcaab7073531")
    assert list(out[0]["plugins"][0]) == list(seed_manifest[0]["plugins"][0]), "key order preserved"
    assert path.read_text().endswith("\n")


def test_bump_moves_the_revision_when_a_declared_plugin_first_resolves(monkeypatch, tmp_path):
    """A hand-declared plugin carries no artifacts, so neither the version nor the plugin count
    moves. The bump used to exit 0 with url/sha256 filled in under an unchanged version — the
    exact manifest ci_gate then rejects ("changes plugins with an unchanged version"), and its
    remedy (`--bump`) had already run, so the PR could not be made to pass."""
    path = _papermc_only(monkeypatch, tmp_path)
    declared = [{"name": "papermc", "version": "26.3-258-p2", "plugins": [
        {"name": "ViaVersion", "slug": "viaversion", "source": "hangar", "mc": ["26.3"],
         "install_as": "ViaVersion.jar"}]}]
    path.write_text(json.dumps(declared, indent=2) + "\n")
    assert rp.main(["--bump"]) == 0
    out = json.loads(path.read_text())
    assert out[0]["plugins"][0]["version"] == "5.12.3"
    assert out[0]["version"] == "26.3-258-p3", "first artifacts are new bytes under the tag"
    # The contract is that the bump produces a manifest its own gate accepts.
    assert ci_gate.gate(declared, out) == []


def test_bump_is_a_noop_when_nothing_changed(monkeypatch, tmp_path):
    path = _papermc_only(monkeypatch, tmp_path)
    resolved = [{"name": "papermc", "version": "26.3-258-p1", "plugins": [
        {"name": "ViaVersion", "slug": "viaversion", "source": "hangar", "mc": ["26.3"],
         "install_as": "ViaVersion.jar", "version": "5.12.3",
         "url": "https://hangarcdn.papermc.io/plugins/ViaVersion/ViaVersion/versions/5.12.3/PAPER/ViaVersion-5.12.3.jar",
         "sha256": "8dec6b62c7ec4f355e59175fc8eaeb825719ae8d308723617097dcaab7073531",
         "deps": [{"slug": "viabackwards", "name": "ViaBackwards", "required": False},
                  {"slug": "viarewind", "name": "ViaRewind", "required": False}]}]}]
    before = json.dumps(resolved, indent=2) + "\n"
    path.write_text(before)
    assert rp.main(["--bump"]) == 0
    assert path.read_text() == before, "an up-to-date manifest must not be rewritten or re-versioned"


def test_only_restricts_the_resolution(monkeypatch, tmp_path):
    path = tmp_path / "images.json"
    monkeypatch.setattr(rp, "MANIFEST", path)
    asked = []
    hangar = _hangar_fetch()

    def fetch(url):
        asked.append(url)
        return hangar(url)

    monkeypatch.setattr(rp, "fetch_json", fetch)
    manifest = [{"name": "papermc", "version": "26.3-258-p1", "plugins": [
        {"name": "ViaVersion", "slug": "viaversion", "source": "hangar", "mc": ["26.3"],
         "install_as": "ViaVersion.jar"}]},
        {"name": "fabric", "version": "26.3-0.20.1-p1", "plugins": [
            {"name": "LuckPerms", "slug": "luckperms", "source": "modrinth", "mc": ["26.3"],
             "install_as": "LuckPerms.jar"}]}]
    path.write_text(json.dumps(manifest, indent=2) + "\n")
    assert rp.main(["--check", "--only", "papermc"]) == 2
    assert any("projects/viaversion" in url for url in asked)
    assert not any("luckperms" in url for url in asked), "--only must not resolve the other image"


def test_a_reuploaded_asset_with_the_same_tag_bumps_the_revision(monkeypatch, tmp_path):
    """GitHub lets a release asset be deleted and re-uploaded under the same tag, so
    `tag_name`, `browser_download_url` and the resolved version are all identical while the bytes
    differ. That is a new plugin revision: writing the new sha256 without moving -pN would have
    Task 3 re-push an image tag that already exists, with different content."""
    path = tmp_path / "images.json"
    monkeypatch.setattr(rp, "MANIFEST", path)
    release = _fixture("github_fabric.json")
    monkeypatch.setattr(rp, "fetch_json", _fetch({"repos/FabricMC/fabric": release}))
    monkeypatch.setattr(rp, "sha256_of_url", lambda url, dest: "b" * 64)  # the re-uploaded asset
    committed = [{"name": "fabric", "version": "26.3-0.20.1-p1", "plugins": [
        {"name": "fabric-api", "slug": "FabricMC/fabric", "source": "github", "mc": ["26.3"],
         "install_as": "fabric-api.jar", "version": "0.167.0+26.3",
         "url": release["assets"][0]["browser_download_url"], "sha256": "a" * 64, "deps": []}]}]
    path.write_text(json.dumps(committed, indent=2) + "\n")
    assert rp.main(["--bump"]) == 0
    out = json.loads(path.read_text())
    assert out[0]["plugins"][0]["version"] == "0.167.0+26.3", "upstream did not publish a new version"
    assert out[0]["plugins"][0]["url"] == committed[0]["plugins"][0]["url"]
    assert out[0]["plugins"][0]["sha256"] == "b" * 64
    assert out[0]["version"] == "26.3-0.20.1-p2", "different bytes must mean a new plugin revision"


def test_dry_run_body_names_plugin_version_sha_and_source(monkeypatch, tmp_path, capsys):
    path = _papermc_only(monkeypatch, tmp_path)
    before = json.dumps(_manifest_with_via("26.3-258-p1"), indent=2) + "\n"
    path.write_text(before)
    assert rp.main(["--dry-run"]) == 2, "an available bump is actionable, so --check/--dry-run exit 2"
    body = capsys.readouterr().out
    assert "5.12.3" in body and "8dec6b62" in body and "hangar" in body
    assert "ViaVersion" in body
    assert path.read_text() == before, "--dry-run writes nothing"
    assert rp.main(["--check"]) == 2
    assert path.read_text() == before, "--check leaves the manifest alone"


def test_check_exits_2_for_an_incompatible_upstream(monkeypatch, tmp_path, capsys):
    path = tmp_path / "images.json"
    monkeypatch.setattr(rp, "MANIFEST", path)
    monkeypatch.setattr(rp, "fetch_json", _fetch({"project/essentialsx/version": _fixture("modrinth_essentialsx.json")}))
    seed = {"name": "EssentialsX", "slug": "essentialsx", "source": "modrinth",
            "mc": ["26.3"], "install_as": "EssentialsX.jar"}
    before = json.dumps([{"name": "papermc", "version": "26.3-258-p1", "plugins": [dict(seed)]}], indent=2) + "\n"
    path.write_text(before)
    assert rp.main(["--check"]) == 2
    assert "2.22.0" in capsys.readouterr().out
    assert path.read_text() == before


def _opanel_entry(monkeypatch):
    """The fabric OPanel pin as the resolver resolves it: newest *fabric* build, whose declared MC
    minimum (26.1) is below the fleet's 26.3 — which installs, and installs without a complaint."""
    monkeypatch.setattr(rp, "fetch_json", _fetch({"repos/opanel-mc/opanel": _fixture("github_opanel.json")}))
    monkeypatch.setattr(rp, "sha256_of_url", lambda url, dest: "d" * 64)
    resolved = rp.resolve_github(rp.Plugin(name="opanel", slug="opanel-mc/opanel", source="github",
                                          install_as="opanel-fabric.jar", mc=["26.3"]), "fabric")
    assert not resolved.stale
    return {"name": "opanel", "slug": "opanel-mc/opanel", "source": "github", "mc": ["26.3"],
            "install_as": "opanel-fabric.jar", "version": resolved.version, "url": resolved.url,
            "sha256": resolved.sha256, "deps": []}


def test_a_multi_loader_release_never_lends_another_loader_the_wrong_jar(monkeypatch):
    """OPPanel ships one jar per loader *and* MC, and none of it says so in the release: the
    asset name is the only evidence. A resolver that matched on MC alone would happily put
    opanel-forge-26.3 on a NeoForge server, or opanel-neoforge-1.21.5 on a Fabric one."""
    monkeypatch.setattr(
        rp, "fetch_json", _fetch({"repos/opanel-mc/opanel": _fixture("github_opanel_2_2_12.json")})
    )
    monkeypatch.setattr(rp, "sha256_of_url", lambda url, dest: "d" * 64)
    base = rp.Plugin(name="opanel", slug="opanel-mc/opanel", source="github", mc=["26.3"])

    paper = rp.resolve_github(dataclasses.replace(base, install_as="opanel-paper.jar"), "papermc")
    assert paper.url.endswith("/opanel-paper-26.1-build-2.2.12.jar"), paper.url
    assert not paper.stale, "26.1 is the minimum game version this jar runs; the image is 26.3"

    fabric = rp.resolve_github(dataclasses.replace(base, install_as="opanel-fabric.jar"), "fabric")
    assert fabric.url.endswith("/opanel-fabric-26.1-build-2.2.12.jar"), fabric.url

    # NeoForge: the newest artifact is for MC 1.21.5, and taking it would brick the node at
    # mod construction — so the manifest excludes the plugin instead, and the resolver's answer
    # here exists only to prove it never reaches for the 26.3 *forge* jar that sits next door.
    neoforge = rp.resolve_github(
        dataclasses.replace(base, mc=["26.2"], install_as="opanel-neoforge.jar"), "neoforge"
    )
    assert neoforge.url.endswith("/opanel-neoforge-1.21.5-build-2.2.12.jar"), neoforge.url
    assert "-forge-26.3" not in neoforge.url

    # The proxy has no artifact at all. A release that names *other* loaders must refuse rather
    # than fall back to a jar that happens not to name one — which is exactly how a paper image
    # used to end up with opanel-forge-26.3 and no staleness flag to show for it.
    with pytest.raises(rp.NoCandidate) as refused:
        rp.resolve_github(dataclasses.replace(base, install_as="opanel-velocity.jar"), "velocity")
    assert "another loader" in str(refused.value)


def test_dry_run_reports_a_pin_upstream_no_longer_supports(monkeypatch, tmp_path, capsys):
    """The one way a github pin goes stale under minimum semantics: upstream's newest release demands
    a newer Minecraft than this server runs. The pin stays where it is, the body says why, and the
    run is actionable — a plugin that can no longer be updated is a human's decision, not a merge."""
    path = tmp_path / "images.json"
    monkeypatch.setattr(rp, "MANIFEST", path)
    monkeypatch.setattr(rp, "fetch_json",
                        _fetch({"repos/opanel-mc/opanel": _fixture("github_opanel_2_2_12.json")}))
    monkeypatch.setattr(rp, "sha256_of_url", lambda url, dest: "d" * 64)
    seed = {"name": "opanel", "slug": "opanel-mc/opanel", "source": "github", "mc": ["1.18"],
            "install_as": "opanel-fabric.jar", "version": "2.2.11",
            "url": "https://github.com/opanel-mc/opanel/releases/download/2.2.11/opanel-fabric-1.19-build-2.2.11.jar",
            "sha256": "d" * 64, "deps": []}
    before = json.dumps([{"name": "fabric", "version": "1.18-0.14.21-p1", "plugins": [seed]}],
                        indent=2) + "\n"
    path.write_text(before)

    assert rp.main(["--dry-run"]) == 2, "upstream dropped this MC: the pin cannot move, so it is actionable"
    body = capsys.readouterr().out
    assert "Left alone" in body and "requires MC >=" in body and "1.18" in body
    assert path.read_text() == before, "--dry-run still writes nothing"


def test_body_states_the_mc_verdict_and_the_dependency_it_adds(monkeypatch, tmp_path, capsys):
    """The reviewer's two questions are per plugin: does it install on the pinned MC, and what
    else does taking it drag in? Both are answered in the body, not by reading the manifest."""
    path = tmp_path / "images.json"
    monkeypatch.setattr(rp, "MANIFEST", path)
    monkeypatch.setattr(rp, "fetch_json", _fetch({
        "versions": _synthetic_hangar(True),
        "projects/12": _fixture("hangar_dep_projects.json")["12"],
    }))
    seed = {"name": "Foo", "slug": "foo", "source": "hangar", "mc": ["26.3"], "install_as": "Foo.jar"}
    path.write_text(json.dumps([{"name": "papermc", "version": "26.3-258-p1", "plugins": [dict(seed)]}],
                               indent=2) + "\n")

    assert rp.main(["--dry-run"]) == 2
    body = capsys.readouterr().out
    assert "26.3 compatible" in body
    assert "+ViaBackwards" in body, "the required dependency this PR adds is named on its parent"
    assert "(new) 1.0" in body, "and the entry it adds is marked as new"


def test_a_bumped_manifest_passes_the_gate(monkeypatch, tmp_path):
    """The PR this bot opens has to pass scripts/ci_gate.py. Prove it on the resolver's own
    output: a plugin pin forced stale, bumped, then gated against the manifest it replaced."""
    import ci_gate

    path = _papermc_only(monkeypatch, tmp_path)
    base = _manifest_with_via("26.3-258-p1")
    path.write_text(json.dumps(base, indent=2) + "\n")

    assert rp.main(["--bump"]) == 0
    head = json.loads(path.read_text())
    assert head[0]["version"] == "26.3-258-p2"
    assert ci_gate.gate(base, head) == []
    assert ci_gate.gate(base, base) == [], "an unchanged manifest is clean too"


def test_a_pin_that_stops_being_stale_is_reported_as_a_change(monkeypatch, tmp_path, capsys):
    """`stale: true` is seeded in the manifest from the week upstream had nothing compatible. It
    describes that run, not the pin: once a compatible build appears the pin moves, so the body
    must show it in the changes table as compatible and must not keep asserting under Staleness
    that this PR leaves it where it is."""
    path = tmp_path / "images.json"
    monkeypatch.setattr(rp, "MANIFEST", path)
    monkeypatch.setattr(rp, "fetch_json", _fetch({"repos/FabricMC/fabric": _fixture("github_fabric.json")}))
    monkeypatch.setattr(rp, "sha256_of_url", lambda url, dest: "b" * 64)
    seeded = {"name": "fabric-api", "slug": "FabricMC/fabric", "source": "github", "mc": ["26.3"],
              "install_as": "fabric-api.jar", "version": "0.166.0+26.3",
              "url": "https://github.com/FabricMC/fabric-api/releases/download/0.166.0%2B26.3/fabric-api-0.166.0%2B26.3.jar",
              "sha256": "a" * 64, "deps": [],
              "note": "upstream ships no 26.3 fabric build; newest is fabric-api-0.165.0+26.1.jar (MC 26.1)",
              "stale": True}
    path.write_text(json.dumps([{"name": "fabric", "version": "26.3-0.20.1-p1", "plugins": [seeded]}],
                               indent=2) + "\n")

    assert rp.main(["--dry-run"]) == 2, "the pin moved, so this is actionable"
    body = capsys.readouterr().out
    assert "0.166.0+26.3 -> 0.167.0+26.3" in body
    assert "26.3 compatible" in body
    assert "Staleness" not in body, "the pin moves in this PR, so it is not a pin that stays"

    assert rp.main(["--bump"]) == 0
    entry = json.loads(path.read_text())[0]["plugins"][0]
    assert "stale" not in entry and "note" not in entry, "the flags describe a run, not a history"


def test_every_server_entry_names_a_base_the_resolver_knows():
    """`LOADERS` is keyed by base, not by server: `lobby` is a server, `fabric` is the base its
    `type` declares. An entry with no `type` resolves by its own name and raises KeyError here
    loudly; an entry with the wrong one would silently fetch another loader's jars, which
    `tests/test_node_lists_agree.py` is what catches."""
    manifest = json.loads((REPO / "containers" / "images.json").read_text())
    bases = {rp.base_of(entry) for entry in manifest}
    assert bases <= set(rp.LOADERS), f"bases with no loader: {bases - set(rp.LOADERS)}"
    assert rp.base_of({"name": "lobby", "type": "fabric"}) == "fabric"
    assert rp.base_of({"name": "fabric"}) == "fabric"  # the pre-per-server shape
