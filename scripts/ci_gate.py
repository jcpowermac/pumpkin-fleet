#!/usr/bin/env python3
"""Gate the change to containers/images.json before it can move a published tag.

`head` is the manifest CI is about to build, `base` the manifest it already built —
containers/images.json at the commit being replaced. A version tag is never re-pushed
(containers/README.md rule 1), so whatever the build consumes has to come with a new
version: the image `args`, and the plugin triples `url install_as sha256` that CI hands
to the plugins stage as PLUGIN_TRIPLETS. An unchanged manifest is deliberately clean —
comparing a manifest with itself is how a re-run and an annotation-only edit both pass.

changed() is the build matrix: the head entries whose identity or version actually
moved, plus images with no base entry at all. An untouched image is skipped rather than
rebuilt, because rebuilding it publishes a new digest under a tag ghcr.io already has.
force= is the workflow_dispatch escape hatch (Ruling 4b): one image named by a human is
built regardless of the diff, which is how an image whose entry never changes gets a
channel and how a Dockerfile-only fix gets a build.

Rollback is promote-only. Merging a revert back to a `-pN` that was already published would
put the image in the matrix and re-push that tag with a new digest — mutating the very tag a
promote moved `stable` to. So a same-series revision that does not move forward is a GateError:
the way back is `scripts/promote.sh` with the older published digest, and a revert you want to
merge forward lands as a new `-pN`.

  ci_gate.py --base <path> --head <path> [--matrix] [--force-image <name>]
  exit 1 on any GateError; --matrix prints the JSON array of images to build (one line,
  for the Actions matrix)
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

# One spelling of the plugin-revision convention, shared with the resolver that writes it.
from resolve_plugins import bump_revision

HEX64 = re.compile(r"^[0-9a-f]{64}$")
# `<server part>-pN`: the plugin revision the whole tag-immutability story turns on.
REVISION = re.compile(r"^(?P<series>.*)-p(?P<n>\d+)$")
# One token, no '/', ending in .jar: it travels inside PLUGIN_TRIPLETS, and plugin-seed.sh
# only converges "$bundled"/*.jar, so any other name builds a bundle nothing will install.
JAR_NAME = re.compile(r"^[^\s/]+\.jar$")


@dataclass
class GateError:
    image: str
    message: str


def _plugins(image: dict) -> list[dict]:
    """A plugin is a dict. A bare string is the pre-resolver shape (images.json on main
    before Task 2), which carries no artifact fields — the base side of a gate compares it.
    """
    return [p if isinstance(p, dict) else {"name": p} for p in image.get("plugins") or []]


def build_identity(image: dict) -> tuple:
    """The bytes the build produces: server args plus the PLUGIN_TRIPLETS it installs.

    A plugin's name/slug/source/mc/deps/note are resolver input and annotation; only the
    triple reaches the image, so editing them must not read as a new artifact.
    """
    triples = tuple(
        sorted((p.get("url") or "", p.get("install_as") or "", p.get("sha256") or "")
               for p in _plugins(image))
    )
    return tuple(sorted((image.get("args") or {}).items())), triples


def version_sort_key(version: str) -> tuple[int, ...] | None:
    """A version as comparable numbers: `26.3-258-p2` -> (26, 3, 258, 2). Splitting on every
    non-digit also drops the `-p`, so the plugin revision becomes the last component and a
    dropped revision sorts below the revision it fell back from. None for any shape this gate
    cannot order, which the monotonicity rule below then leaves to a human."""
    parts = re.split(r"\D+", version)
    if not parts[0].isdigit() or not all(p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)


def gate(base: list[dict], head: list[dict]) -> list[GateError]:
    built = {i["name"]: i for i in base}
    errors: list[GateError] = []
    for image in head:
        name, version = image["name"], image.get("version") or ""
        plugins = _plugins(image)

        # A server image is its base's Dockerfile built with that server's plugin triples, and the
        # workflow builds `containers/<type>/Dockerfile` from this key. A typo here is a build that
        # fails on a missing path in a runner log, so say what is missing here instead.
        base = image.get("type") or name
        if not (Path(__file__).resolve().parents[1] / "containers" / base / "Dockerfile").is_file():
            errors.append(GateError(
                name,
                f"{name} declares type {base!r} and there is no containers/{base}/Dockerfile to "
                "build it from; type is the server family, one of the directories under containers/",
            ))

        for plugin in plugins:
            sha = plugin.get("sha256") or ""
            if not HEX64.match(sha):
                errors.append(GateError(
                    name,
                    f"plugin {plugin.get('name')} pins sha256 {sha!r}: expected 64 hex, "
                    "the digest ADD --checksum verifies (run scripts/resolve_plugins.py --bump)",
                ))
            if not plugin.get("url"):
                errors.append(GateError(
                    name,
                    f"plugin {plugin.get('name')} has no url: PLUGIN_TRIPLETS cannot be "
                    "derived from it, so CI cannot ship it",
                ))
            install_as = plugin.get("install_as") or ""
            if not JAR_NAME.match(install_as):
                errors.append(GateError(
                    name,
                    f"plugin {plugin.get('name')} has install_as {install_as!r}: it is the jar "
                    "name inside the `url install_as sha256` triplet the build writes, so it "
                    "must be one non-empty token with no whitespace, no '/', and a .jar suffix",
                ))

        # A bare series with plugins still declared is both breaches at once, and the remedy
        # (give the tag a new -pN) is what this message names — so the monotonicity rule below
        # stays quiet rather than reporting the same tag twice.
        missing_revision = bool(plugins and not REVISION.match(version))
        if missing_revision:
            errors.append(GateError(
                name,
                f"{name}:{version} ships {len(plugins)} plugin(s) with no -pN revision in "
                "the version; the plugin set is part of what the tag names",
            ))

        previous = built.get(name)
        if previous is None:
            continue
        previous_version = previous.get("version") or ""
        if build_identity(previous) != build_identity(image) and previous_version == version:
            errors.append(GateError(
                name,
                f"{name}:{version} changes args or plugins with an unchanged version, "
                f"and that tag is already published — it has to become {bump_revision(version)}",
            ))

        # The version may only move forward — across a server series too. Scoping this to one
        # series left a merged server-downgrade (`26.4-300-p1` -> `26.3-258-p2`) free to rebuild
        # and re-push the older version tag with a new digest, and dropping the suffix entirely
        # (`26.3-258-p2` -> `26.3-258`, the plain revert of the commit that introduced plugins)
        # re-pushes the bare tag ghcr served before it.
        head_key, base_key = version_sort_key(version), version_sort_key(previous_version)
        # `not missing_revision` as before: an image that ships plugins with no -pN has already
        # been reported for that, and a second complaint about the same edit is noise.
        backwards = bool(
            version != previous_version and not missing_revision
            and head_key and base_key and head_key < base_key
        )
        # A downgrade that is a decision rather than a revert: pinning a loader to what its
        # forwarding mod supports (`neoforge` 26.2.0.95, because Proxy Compatible Forge covers
        # Minecraft up to 26.2) publishes a lower server version that was never published, so
        # no revision bump describes it. The manifest is the only place that decision can be
        # written down, so it is required to be written down: `"downgrade": "<why>"`, non-empty.
        reason = (image.get("downgrade") or "").strip()
        if backwards and not reason:
            errors.append(GateError(
                name,
                f"{name}:{version} reverts to an already-published revision of "
                f"{name}:{previous_version}. Rollback is promote-only — run scripts/promote.sh "
                f"with the older digest; to merge the reverted content, re-land it as "
                f"{bump_revision(previous_version)}, or declare the downgrade: \"downgrade\": "
                "\"<why this version is lower on purpose>\"",
            ))
        elif reason and version != previous_version and not backwards:
            # An allowance outliving its downgrade would let the next accidental revert through.
        # A manifest compared against itself (a re-run, an annotation-only edit) is not that
        # case: nothing is being published, so nothing is stale.
            errors.append(GateError(
                name,
                f"{name} declares a downgrade reason but {name}:{version} does not go below the "
                f"published {name}:{previous_version} — delete the key",
            ))
    return errors


def declared_downgrades(base: list[dict], head: list[dict]) -> list[str]:
    """The downgrades the manifest declares, as lines for CI to print: a human reading a green
    build should see that a server version moved backwards and why."""
    built = {i["name"]: i for i in base}
    lines = []
    for image in head:
        reason = (image.get("downgrade") or "").strip()
        previous = built.get(image["name"])
        if not reason or previous is None:
            continue
        lines.append(
            f"{image['name']}: {previous.get('version')} -> {image.get('version')} "
            f"(declared downgrade: {reason})"
        )
    return lines


def changed(base: list[dict], head: list[dict], force: str | None = None) -> list[dict]:
    built = {i["name"]: i for i in base}
    out = []
    for image in head:
        previous = built.get(image["name"])
        if (
            image["name"] == force
            or previous is None
            or (previous.get("version"), build_identity(previous))
            != (image.get("version"), build_identity(image))
        ):
            out.append(image)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Gate containers/images.json changes.")
    parser.add_argument("--base", type=Path, required=True, help="manifest CI already published")
    parser.add_argument("--head", type=Path, required=True, help="manifest CI is about to build")
    parser.add_argument("--matrix", action="store_true", help="print the images to build as JSON")
    parser.add_argument("--force-image", default="", help="image to build even if its entry is unchanged")
    args = parser.parse_args(argv)

    base = json.loads(args.base.read_text())
    head = json.loads(args.head.read_text())
    errors = gate(base, head)
    for line in declared_downgrades(base, head):
        print(f"note: {line}", file=sys.stderr)
    if args.force_image and args.force_image not in {i["name"] for i in head}:
        errors.append(GateError(args.force_image, "not an image in the manifest — a forced dispatch name is a typo"))
    for error in errors:
        print(f"{error.image}: {error.message}", file=sys.stderr)
    if errors:
        return 1
    if args.matrix:
        print(json.dumps(changed(base, head, args.force_image or None), separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
