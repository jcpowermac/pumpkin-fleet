"""Base images are a security surface, so an old pin is a test failure, not a preference.

Every `FROM` in `containers/` must appear in `PINNED` below. That is what stops a stale
distro sneaking back in: `fedora:42` sat in four Dockerfiles while Fedora 45 was the current
release, and 42 was long past end of life, so upstream's CVE fixes never reached the images we ship.

Bumping a base is normal maintenance, not a refactor: edit the `FROM` line *and* `PINNED` in the
same commit, after checking what the registry actually offers with `scripts/check-base-images.py`
(which is deliberately not run by CI — see its docstring).
"""

import pathlib
import re

CONTAINERS = pathlib.Path(__file__).resolve().parent.parent / "containers"

# The complete set of bases the fleet builds from — newest *released* of each, checked 2026-12-02
# against the project's own site and not a registry tag listing (which happily serves branched
# Fedora composes): Fedora 45 is current (docs.fedoraproject.org/en-US/releases/f45 answers, f46 is
# 404) and only 45 and 44 still get CVE fixes; Python 3.15 (released 2026-10-09); Temurin 25, the
# current Java LTS — 26 and 27 are GA but short-lived feature releases, so staying is deliberate.
PINNED = {
    "docker.io/library/fedora:45",
    "docker.io/library/python:3.15-alpine",
    "eclipse-temurin:25-jdk-ubi10-minimal",
    "eclipse-temurin:25-jre-ubi10-minimal",
}

# Fedora supports only the newest two releases, so a pin older than this is unpatched by
# definition. check-base-images.py tells you when to raise it (and what to raise it to).
FEDORA_MINIMUM = 45


def _froms():
    """(dockerfile, base ref) for every FROM, skipping `FROM <build-stage-name>` aliases."""
    for path in sorted(CONTAINERS.glob("*/Dockerfile")):
        for line in path.read_text().splitlines():
            m = re.match(r"^FROM\s+(\S+)", line)
            if m and ("." in m.group(1) or ":" in m.group(1) or "temurin" in m.group(1)):
                yield path, m.group(1)


def test_every_base_is_declared_and_current():
    seen = set()
    for path, ref in _froms():
        seen.add(ref)
        assert ref in PINNED, f"{path}: base {ref!r} is not the declared current set {sorted(PINNED)}"
    assert seen == PINNED, f"declared bases nobody uses (delete them): {sorted(PINNED - seen)}"


def test_one_fedora_pin_for_the_whole_fleet():
    """Divergent distro pins mean half the images age out unnoticed."""
    fedora = {ref for _, ref in _froms() if ref.startswith("docker.io/library/fedora")}
    assert len(fedora) == 1, f"more than one Fedora pin in the fleet: {sorted(fedora)}"
    major = int(next(iter(fedora)).rsplit(":", 1)[1])
    assert major >= FEDORA_MINIMUM, f"Fedora {major} is EOL; raise it and FEDORA_MINIMUM"
