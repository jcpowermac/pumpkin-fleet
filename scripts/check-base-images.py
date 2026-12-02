#!/usr/bin/env python3
"""Report every container base the fleet pins against, and what the registry offers now.

Security is why this exists: `fedora:42` sat in four Dockerfiles while Fedora 46 was current, and 42
is two releases past end of life — the CVEs upstream fixed never reached the images we ship. Fedora
supports only the newest two releases, so anything older than newest-1 is unpatched by definition.

    uv run python scripts/check-base-images.py        # read-only report
    uv run python scripts/check-base-images.py -q     # only what to bump; exit 1 if anything

Deliberately **not** wired into CI: a red `tests` job silently un-publishes the images of the push
that follows it (spike-notes §29), and a network check must never get to do that. Run it when
touching a Dockerfile, when a CVE lands, or after any gap; then bump each `FROM` line and `PINNED`
in `tests/test_container_bases.py` in the same commit, and prove the builds with
`scripts/fleet/45-prove-release.sh`.

Exits 0 when every pin is current, 1 when something can move, 3 when the registry was unreachable
(so a firewall never reads as "all current").
"""

import argparse
import json
import pathlib
import re
import sys
import urllib.error
import urllib.request

DOCKERFILES = sorted(pathlib.Path(__file__).resolve().parent.parent.glob("containers/*/Dockerfile"))
ACCEPT = ", ".join(
    [
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    ]
)
PROBE_AHEAD = 6  # how many releases ahead of the pin to look for
# Java LTS majors: 8, 11, 17, 21, 25, 29 — every two years since 17. The fleet rides LTS, so the
# checker does not shout about GA feature releases it must not chase (see _newer_for).
def _is_lts(major: int) -> bool:
    return major in (8, 11) or (major >= 17 and (major - 17) % 4 == 0)


def pinned():
    """Every base ref in the tree, deduped and in stable order."""
    refs = set()
    for path in DOCKERFILES:
        for line in path.read_text().splitlines():
            m = re.match(r"^FROM\s+(\S+)", line)
            if not m:
                continue
            ref = m.group(1)
            if "." not in ref and ":" not in ref and "temurin" not in ref:
                continue  # a stage alias (FROM plugins), not a registry base
            refs.add(ref)
    return sorted(refs)


def _get(url, headers, method="GET"):
    req = urllib.request.Request(url, headers=headers, method=method)
    return urllib.request.urlopen(req, timeout=25)


def _status(url, headers=None):
    try:
        return _get(url, headers or {"User-Agent": "check-base-images"}).getcode()
    except urllib.error.HTTPError as e:
        return e.code


def _token(repo):
    url = f"https://auth.docker.io/token?service=registry.docker.io&scope=repository:{repo}:pull"
    return json.load(_get(url, {"User-Agent": "check-base-images"}))["token"]


def _tag_exists(repo, tag, token):
    """GET, not HEAD: the registry answers manifest GETs and rejects HEAD, and a check that cannot
    see the newer tag reads as "current", which is the one wrong answer this script may give."""
    headers = {"User-Agent": "check-base-images", "Authorization": f"Bearer {token}", "Accept": ACCEPT}
    try:
        _get(f"https://registry-1.docker.io/v2/{repo}/manifests/{tag}", headers).close()
        return True
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False
        # Anything else (401/403 included) means we could not tell — report unreachable rather
        # than "current", which is the one wrong answer this script may give.
        raise


def split(ref):
    """Registry path and tag. `docker.io/` must come off and official images need their `library/`
    namespace back, or the pull token's scope does not match the manifest path and the registry
    answers 401 — which a staleness check must never report as "current"."""
    repo, _, tag = ref.rpartition(":")
    repo = (repo or ref).removeprefix("docker.io/")
    return (f"library/{repo}" if "/" not in repo else repo), tag


def _fedora_released(major, token_note=""):
    """A Docker Hub tag is NOT evidence that a Fedora release shipped — the registry serves branched
    composes (`fedora:46` existed while 46 was unreleased; the fleet would have shipped an
    unreleased distro). Fedora publishes release notes only for released versions, so
    docs.fedoraproject.org/en-US/releases/fNN is the question to ask, and the tag must exist too."""
    return _status(f"https://docs.fedoraproject.org/en-US/releases/f{major}") == 200


def _newer_for(ref, repo, tag, token):
    """Newest tag to move to, or None if the pin is current. Each base asks its own project."""
    m = re.match(r"^(\d+)(.*)$", tag)
    if not m:
        return None
    major, suffix = int(m.group(1)), m.group(2)
    if repo == "library/fedora":  # newest released wins, not the first one up
        for n in range(major + PROBE_AHEAD, major, -1):
            if _fedora_released(n) and _tag_exists(repo, f"{n}", token):
                return f"{n}"
        return None
    if repo == "library/python":  # python tags a minor as 3.N-alpine; a registry tag IS a release
        minor = int(tag[len(str(major)):].lstrip(".").split("-")[0]) if "." in tag else None
        if minor is None:
            return None
        for n in range(minor + PROBE_AHEAD, minor, -1):
            if _tag_exists(repo, f"3.{n}{suffix}", token):
                return f"3.{n}{suffix}"
        return None
    if "temurin" in repo:  # ride the LTS: 26/27 are GA feature releases with ~6 months of fixes
        for n in range(major + 1, major + PROBE_AHEAD + 1):
            if _is_lts(n) and _tag_exists(repo, f"{n}{suffix}", token):
                return f"{n}{suffix}"
        return None
    for n in range(major + PROBE_AHEAD, major, -1):  # anything else: same flavor, higher number
        if _tag_exists(repo, f"{n}{suffix}", token):
            return f"{n}{suffix}"
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-q", "--quiet", action="store_true", help="print only what to bump")
    args = ap.parse_args()

    stale, unreachable = [], []
    for ref in pinned():
        repo, tag = split(ref)
        try:
            token = _token(repo)
            newer = _newer_for(ref, repo, tag, token)
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as e:
            unreachable.append((ref, str(e)[:60]))
            continue
        if newer:
            stale.append((ref, f"{repo}:{newer}"))
        if not args.quiet:
            print(f"{'BUMP' if newer else 'ok  '}  {ref:42s} {f'-> {repo}:{newer}' if newer else ''}")

    if unreachable:
        for ref, why in unreachable:
            print(f"??    {ref:42s} registry unreachable: {why}", file=sys.stderr)
        return 3
    if stale:
        print(f"\n{len(stale)} base image(s) behind upstream. Bump the FROM and "
              "tests/test_container_bases.py::PINNED together, then prove the builds.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
