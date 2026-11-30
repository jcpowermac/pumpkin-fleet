"""scripts/ci_gate.py is the CI half of "a version tag is never re-pushed".

It compares the manifest CI is about to build (`head`) with the manifest it already
built and published (`base`, i.e. containers/images.json at the commit being replaced).
Anything the build consumes — the image `args` and the plugin triples `url install_as
sha256` that become PLUGIN_TRIPLETS — moving under an unchanged `version` is rejected,
and the changed set decides the build matrix so an untouched image is never rebuilt
under its own published tag.
"""
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
# scripts/ holds plain scripts, not a package; import it the way CI invokes it.
sys.path.insert(0, str(REPO / "scripts"))
import ci_gate  # noqa: E402

LUCKPERMS_URL = "https://cdn.modrinth.com/data/Vebnzrzj/versions/b0mk8uS6/LuckPerms-Bukkit-5.5.71.jar"
LUCKPERMS_NEW_URL = "https://cdn.modrinth.com/data/Vebnzrzj/versions/DzQPkkXY/LuckPerms-Fabric-5.5.85.jar"
VIA_URL = "https://hangarcdn.papermc.io/plugins/ViaVersion/ViaVersion/versions/5.12.3/PAPER/ViaVersion-5.12.3.jar"
SHA_A = "49cecb66fa1fd22a133039a490e9c1e5095a238e7cd66eb9d2a16fe6c897550d"
SHA_B = "18598fcb95a83f6723d8bc68a905500ed5ecac92e9909ce1f25409cdebe2df49"
SHA_C = "8dec6b62c7ec4f355e59175fc8eaeb825719ae8d308723617097dcaab7073531"


def _plugins():
    return [
        {
            "name": "LuckPerms",
            "slug": "luckperms",
            "source": "modrinth",
            "install_as": "LuckPerms.jar",
            "version": "v5.5.71-bukkit",
            "url": LUCKPERMS_URL,
            "sha256": SHA_A,
        }
    ]


def _image(**over) -> dict:
    image = {
        "name": "papermc",
        "version": "26.3-258-p1",
        "args": {"PAPER_VERSION": "26.3-258", "PAPER_SHA256": "c5df5fb9f6155e48380c67c6e2b2dc25"},
        "plugins": _plugins(),
    }
    image.update(over)
    return image


def _velocity() -> dict:
    return {
        "name": "velocity",
        "version": "4.3.1-45",
        "args": {"VELOCITY_VERSION": "4.3.1-45", "VELOCITY_SHA256": "0844bcabdcdb4f5b875906fd4c3365bc"},
        "plugins": [],
    }


def _plugin(**over) -> dict:
    plugin = _plugins()[0]
    plugin.update(over)
    return [plugin]


def _errors(base, head):
    return ci_gate.gate(base, head)


def test_plugin_change_without_version_bump_is_rejected():
    # LuckPerms moved to a newer release: new url and sha256, image version left alone.
    head = [_image(plugins=_plugin(version="v5.5.85-bukkit", url=LUCKPERMS_NEW_URL, sha256=SHA_B))]
    errors = _errors([_image()], head)
    assert [e.image for e in errors] == ["papermc"]
    assert "26.3-258-p1" in errors[0].message


def test_same_version_twice_is_rejected():
    # Review Focus 4's CI half: papermc:26.3-258-p1 is published once, so the same
    # version with a different plugin set must not be built again under it.
    grown = _plugins() + [{"name": "ViaVersion", "install_as": "ViaVersion.jar", "url": VIA_URL,
                           "version": "5.12.3", "sha256": SHA_C}]
    errors = _errors([_image()], [_image(plugins=grown)])
    assert len(errors) == 1 and errors[0].image == "papermc"
    assert "-p" in errors[0].message  # tells the human to move the plugin revision


def test_plugin_artifact_identity_change_without_version_bump_is_rejected():
    # A hand edit of sha256 alone, and of url alone, are the same breach as a new release.
    sha_only = _errors([_image()], [_image(plugins=_plugin(sha256=SHA_C))])
    url_only = _errors([_image()], [_image(plugins=_plugin(url=VIA_URL))])
    assert [e.image for e in sha_only] == ["papermc"]
    assert [e.image for e in url_only] == ["papermc"]


def test_server_arg_change_without_version_bump_is_rejected():
    # args are part of the same identity: PAPER_VERSION is the jar the image installs.
    args = {"PAPER_VERSION": "26.3-259", "PAPER_SHA256": "c5df5fb9f6155e48380c67c6e2b2dc25"}
    errors = _errors([_image()], [_image(args=args)])
    assert [e.image for e in errors] == ["papermc"]


def test_unresolved_plugin_entry_is_rejected():
    missing_sha = _errors([_image()], [_image(plugins=_plugin(sha256=None))])
    bad_sha = _errors([_image()], [_image(plugins=_plugin(sha256="deadbeef"))])
    missing_url = _errors([_image()], [_image(plugins=_plugin(url=None))])
    assert [e.message for e in missing_sha if e.image == "papermc"][0].startswith("plugin LuckPerms pins sha256")
    assert [e.message for e in bad_sha if e.image == "papermc"][0].startswith("plugin LuckPerms pins sha256")
    assert any("PLUGIN_TRIPLETS" in e.message for e in missing_url)


def test_plugin_images_need_a_plugin_revision():
    # 26.3-258 with plugins would read as "the plain server build" to anyone auditing a tag.
    errors = _errors([_image()], [_image(version="26.3-258")])
    assert [e.image for e in errors] == ["papermc"]
    assert "-p" in errors[0].message
    # An image that ships no plugins keeps the bare server version.
    assert _errors([_velocity()], [_velocity()]) == []


def test_clean_manifest_has_no_errors():
    committed = json.loads((REPO / "containers" / "images.json").read_text())
    assert ci_gate.gate(committed, committed) == []


def test_p_revision_bump_with_plugin_change_is_allowed():
    head = _image(
        version="26.3-258-p2",
        plugins=_plugin(version="v5.5.85-bukkit", url=LUCKPERMS_NEW_URL, sha256=SHA_B),
    )
    assert _errors([_image()], [head]) == []


def test_unchanged_images_are_skipped_from_the_build_matrix():
    head = _image(
        version="26.3-258-p2",
        plugins=_plugin(version="v5.5.85-bukkit", url=LUCKPERMS_NEW_URL, sha256=SHA_B),
    )
    base = [_image(), _velocity()]
    built = ci_gate.changed(base, [head, _velocity()])
    assert [i["name"] for i in built] == ["papermc"]


def test_a_new_image_is_built_even_when_the_rest_is_untouched():
    fresh = {"name": "fabric", "version": "26.3-0.20.1-p1", "args": {}, "plugins": _plugin()}
    built = ci_gate.changed([_image(), _velocity()], [_image(), _velocity(), fresh])
    assert [i["name"] for i in built] == ["fabric"]


def test_annotation_only_edits_never_rebuild_a_published_tag():
    # note/deps/name text is resolver input, not something the build consumes.
    annotated = _plugins()
    annotated[0]["note"] = "considered a newer release"
    annotated[0]["deps"] = [{"slug": "vault", "name": "Vault", "required": False}]
    built = ci_gate.changed([_image()], [_image(plugins=annotated)])
    assert built == []
    assert ci_gate.gate([_image()], [_image(plugins=annotated)]) == []


def test_a_reverted_plugin_revision_is_rejected():
    # The design's rollback is promote-only. Merging a revert back to -p1 would put the
    # image in the matrix and re-push papermc:26.3-258-p1 with a digest that is not the one
    # the rollback pointed stable at — the tag the fleet was moved to would mutate.
    errors = _errors([_image(version="26.3-258-p2")], [_image(version="26.3-258-p1")])
    assert [e.image for e in errors] == ["papermc"]
    assert "promote" in errors[0].message and "-p" in errors[0].message


def test_a_revert_that_drops_the_revision_entirely_is_rejected():
    # A plain `git revert` of the commit that introduced plugins sends the entry back to
    # 26.3-258 with plugins: [] — no page calls that a revert, because neither side parses as
    # -pN. Building it re-pushes 26.3-258, the tag ghcr already serves (the pre-plugin build).
    errors = _errors([_image(version="26.3-258-p2")], [_image(version="26.3-258", plugins=[])])
    assert [e.image for e in errors] == ["papermc"]
    assert "26.3-258-p3" in errors[0].message, "it must name the revision to re-land as"


def test_a_server_upgrade_that_drops_the_revision_still_builds():
    # 26.3-258-p2 -> 26.4-300 is a new server jar under a new series, so the bare tag is new.
    head = [_image(version="26.4-300", plugins=[],
                   args={"PAPER_VERSION": "26.4-300", "PAPER_SHA256": "c5df5fb9f6155e48380c67c6e2b2dc25"})]
    assert _errors([_image(version="26.3-258-p2")], head) == []


def test_a_downgrade_across_server_series_is_rejected():
    # Reverting a merged server bump — main's 26.4-300-p1 back to 26.3-258-p2 — changed the
    # version, so the same-version rule skipped it and the series-scoped revert rules saw
    # nothing. The matrix then rebuilt it and re-pushed 26.3-258-p2, a tag ghcr already serves
    # (the revision label guarantees a different digest), moving the tag→digest evidence that
    # promote.sh trusts.
    base = [_image(version="26.4-300-p1",
                   args={"PAPER_VERSION": "26.4-300", "PAPER_SHA256": "c5df5fb9f6155e48380c67c6e2b2dc25"})]
    head = [_image(version="26.3-258-p2")]
    errors = _errors(base, head)
    assert [e.image for e in errors] == ["papermc"], errors
    assert "promote" in errors[0].message


def test_a_declared_downgrade_is_allowed_and_announced():
    # NeoForge's loader is pinned to what Proxy Compatible Forge supports, so the version moves
    # *backwards* on purpose and no revision bump describes it. The manifest says why; the gate
    # listens, and CI prints the note so a green build cannot hide the move.
    base = [_image(name="neoforge", version="26.3.0.115", args={"NEOFORGE_VERSION": "26.3.0.115"})]
    head = [_image(name="neoforge", version="26.2.0.95-p1", args={"NEOFORGE_VERSION": "26.2.0.95"},
                   downgrade="Proxy Compatible Forge covers Minecraft up to 26.2")]
    assert _errors(base, head) == []
    notes = ci_gate.declared_downgrades(base, head)
    assert len(notes) == 1 and "26.3.0.115 -> 26.2.0.95-p1" in notes[0], notes


def test_a_stale_downgrade_allowance_is_refused():
    # An allowance that outlives its downgrade is how the next accidental revert gets through.
    same = _image(version="26.3-258-p2", downgrade="no longer true")
    errors = _errors([_image(version="26.3-258-p1")], [same])
    assert [e.image for e in errors] == ["papermc"], errors
    assert "delete the key" in errors[0].message


def test_an_empty_downgrade_reason_is_not_a_declaration():
    base = [_image(version="26.4-300-p1", args={"PAPER_VERSION": "26.4-300"})]
    head = [_image(version="26.3-258-p2", downgrade="   ")]
    errors = _errors(base, head)
    assert errors and "declare the downgrade" in errors[0].message, errors


def test_a_bare_series_downgrade_is_rejected():
    # velocity declares no plugins and carries no -pN: the same breach with nothing in the
    # version to compare but the series itself.
    older = _velocity() | {"version": "4.3.1-44"}
    errors = _errors([_velocity()], [older])
    assert [e.image for e in errors] == ["velocity"], errors


def test_a_same_series_no_op_is_not_a_reverted_revision():
    # An unchanged manifest (a re-run, an annotation-only edit) must stay clean: it builds nothing.
    assert _errors([_image(version="26.3-258-p2")], [_image(version="26.3-258-p2")]) == []


def test_a_lower_revision_in_a_new_server_series_is_allowed():
    # 26.3-258-p2 -> 26.4-300-p1 is a server upgrade, not a rollback.
    base = [_image(version="26.3-258-p2")]
    head = [_image(
        version="26.4-300-p1",
        args={"PAPER_VERSION": "26.4-300", "PAPER_SHA256": "c5df5fb9f6155e48380c67c6e2b2dc25"},
    )]
    assert _errors(base, head) == []


def test_install_as_is_validated():
    # containers.yml writes `url install_as sha256` triples: a missing or space-bearing
    # install_as means an empty jar name or a ragged triplet list. Not a .jar is worse than
    # either: the build bakes that name verbatim, plugin-seed.sh only converges *.jar, so the
    # gate would pass a manifest whose plugin can never load.
    missing = _errors([_image()], [_image(plugins=_plugin(install_as=None))])
    spaced = _errors([_image()], [_image(plugins=_plugin(install_as="Luck Perms.jar"))])
    pathed = _errors([_image()], [_image(plugins=_plugin(install_as="plugins/LuckPerms.jar"))])
    notjar = _errors([_image()], [_image(plugins=_plugin(install_as="LuckPerms"))])
    assert any("install_as" in e.message for e in missing)
    assert any("install_as" in e.message for e in spaced)
    assert any("install_as" in e.message for e in pathed)
    assert any("install_as" in e.message for e in notjar), notjar


def test_a_forced_dispatch_image_is_built_even_when_unchanged():
    # Ruling 4b: a forced dispatch is how a channel gets seeded for an image whose entry
    # never changes (velocity, neoforge) and how a Dockerfile-only fix gets built.
    manifest = [_image(), _velocity()]
    assert ci_gate.changed(manifest, manifest) == []
    assert [i["name"] for i in ci_gate.changed(manifest, manifest, force="velocity")] == ["velocity"]


def test_an_empty_dispatch_input_changes_nothing():
    manifest = [_image(), _velocity()]
    assert ci_gate.changed(manifest, manifest, force="") == []
    assert ci_gate.changed(manifest, manifest, force=None) == []


def test_a_forced_dispatch_adds_only_the_image_it_names():
    # --force-image is a lever for one image (the force-rebuild after a Dockerfile-only fix), not
    # a "build everything": papermc is here because it changed, velocity because it was named,
    # fabric because nothing about it changed and nothing named it — so it must not be rebuilt
    # under a tag ghcr already serves.
    moved = _image(version="26.3-258-p2", plugins=_plugin(sha256=SHA_C))
    fabric = {"name": "fabric", "version": "26.3-0.20.1-p1", "args": {}, "plugins": []}
    base = [_image(), _velocity(), fabric]
    head = [moved, _velocity(), fabric]
    built = ci_gate.changed(base, head, force="velocity")
    assert [i["name"] for i in built] == ["papermc", "velocity"], built


def test_a_legacy_base_manifest_does_not_crash_the_gate():
    # images.json on main before Task 2 declared plugins as bare names, so the first gated
    # merge compares against that shape.
    legacy = [_image(version="26.3-258", plugins=["LuckPerms"]), _velocity()]
    head = [_image(), _velocity()]
    assert ci_gate.gate(legacy, head) == []
    assert [i["name"] for i in ci_gate.changed(legacy, head)] == ["papermc"]


def test_cli_exits_1_and_names_the_breach(tmp_path, capsys):
    base, head = tmp_path / "base.json", tmp_path / "head.json"
    base.write_text(json.dumps([_image()]))
    head.write_text(json.dumps([_image(plugins=_plugin(sha256=SHA_C))]))
    assert ci_gate.main(["--base", str(base), "--head", str(head)]) == 1
    err = capsys.readouterr().err
    assert "papermc" in err and "26.3-258-p1" in err


def test_cli_force_image_adds_an_unchanged_image(tmp_path, capsys):
    manifest = json.dumps([_image(), _velocity()])
    base, head = tmp_path / "base.json", tmp_path / "head.json"
    base.write_text(manifest)
    head.write_text(manifest)
    argv = ["--base", str(base), "--head", str(head), "--matrix", "--force-image", "velocity"]
    assert ci_gate.main(argv) == 0
    assert [i["name"] for i in json.loads(capsys.readouterr().out)] == ["velocity"]


def test_cli_rejects_a_force_image_that_is_not_in_the_manifest(tmp_path, capsys):
    manifest = json.dumps([_image(), _velocity()])
    base, head = tmp_path / "base.json", tmp_path / "head.json"
    base.write_text(manifest)
    head.write_text(manifest)
    argv = ["--base", str(base), "--head", str(head), "--matrix", "--force-image", "pumpkin"]
    assert ci_gate.main(argv) == 1
    assert "pumpkin" in capsys.readouterr().err


def test_cli_matrix_prints_only_the_images_to_build(tmp_path, capsys):
    base, head = tmp_path / "base.json", tmp_path / "head.json"
    base.write_text(json.dumps([_image(), _velocity()]))
    moved = _image(
        version="26.3-258-p2",
        plugins=_plugin(version="v5.5.85-bukkit", url=LUCKPERMS_NEW_URL, sha256=SHA_B),
    )
    head.write_text(json.dumps([moved, _velocity()]))
    assert ci_gate.main(["--base", str(base), "--head", str(head), "--matrix"]) == 0
    assert [i["name"] for i in json.loads(capsys.readouterr().out)] == ["papermc"]
