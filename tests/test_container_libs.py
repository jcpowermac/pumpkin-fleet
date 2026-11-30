"""Every /opt/lib script an entrypoint sources must be COPYed into the image that runs it.

A container image's Dockerfile and its entrypoint are two files, so nothing but a real boot
proves they agree: an entrypoint that sources a lib nobody copied fails on the first deploy, on
a live node, with `No such file or directory`. This happened to `neoforge` when Task 5 added
`seed_plugins` to its entrypoint and only copied `proxy-config.sh`.
"""
import re
from pathlib import Path

import pytest

CONTAINERS = Path(__file__).resolve().parent.parent / "containers"
IMAGES = sorted(d.name for d in CONTAINERS.iterdir() if (d / "Dockerfile").is_file())


@pytest.mark.parametrize("image", IMAGES)
def test_the_entrypoint_only_sources_libs_the_dockerfile_copies(image):
    entrypoint = (CONTAINERS / image / "entrypoint.sh").read_text()
    dockerfile = (CONTAINERS / image / "Dockerfile").read_text()
    sourced = set(re.findall(r"^\.\s+/opt/lib/([\w.-]+\.sh)", entrypoint, re.MULTILINE))
    assert sourced, f"{image}: entrypoint sources no lib — has the converge gone missing?"
    copied = set(re.findall(r"COPY\s.*?/opt/lib/([\w.-]+\.sh)", dockerfile))
    assert sourced <= copied, (
        f"{image}: entrypoint sources {sorted(sourced - copied)}, which its Dockerfile never "
        f"copies into /opt/lib (it copies {sorted(copied)})"
    )
