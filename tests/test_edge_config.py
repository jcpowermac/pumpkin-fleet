"""The edge's traefik config, checked as text before it ever reaches a box.

These are the invariants the design says a healthy-looking traefik can violate silently: a dashboard
switched on, a router on cleartext 80, a wildcard resolver assumed, or the operator's ACME address
committed. `traefik validate` proves the file parses; only these assertions prove what it means."""
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
STATIC = REPO / "configs" / "traefik" / "traefik.yml"
ROUTERS = REPO / "configs" / "traefik" / "dynamic" / "routers.yml"
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def _text_raw(path):
    return path.read_text()


def _code(path):
    """The file without comment lines: the assertions below are about what traefik reads, and this
    config explains itself in comments that name the very things it forbids."""
    return "\n".join(
        line for line in _text_raw(path).splitlines() if not line.strip().startswith("#")
    )


@pytest.mark.parametrize("path", [STATIC, ROUTERS])
def test_the_config_is_yaml(path):
    yaml = pytest.importorskip("yaml")
    yaml.safe_load(_text_raw(path))


def test_acme_is_http01_with_the_account_address_left_to_the_deploy():
    text = _code(STATIC)
    assert "httpChallenge" in text
    assert re.search(r"storage: /etc/traefik/acme\.json", text)
    assert "acme-v02.api.letsencrypt.org" in text
    assert "${ACME_EMAIL}" in text, "the deploy substitutes this; the repo must not carry an address"


def test_nothing_extra_listens():
    text = _code(STATIC)
    for banned in ("api:", "dashboard", "ping:"):
        assert banned not in text, f"{banned} would open a control surface on the only public box"


def test_plain_http_redirects_and_carries_no_service():
    web = _code(STATIC).split("websecure:")[0]
    assert "redirections" in web and "to: websecure" in web
    assert "routers" not in web


def test_every_router_tls_names_the_resolver_because_a_wildcard_is_impossible():
    text = _code(ROUTERS)
    assert text.count("certResolver: le") == text.count("tls:")


def test_the_only_route_is_the_idp_and_nothing_is_gated_yet():
    text = _code(ROUTERS)
    assert "Host(`auth.schcal.org`)" in text
    assert "entryPoints: [websecure]" in text
    assert "http://10.10.10.53:9000" in text
    assert "forwardAuth" not in text, "day one configures the outpost, it does not gate on it"


def test_no_router_is_attached_to_cleartext_80():
    assert "entryPoints: [web]" not in _code(ROUTERS)


@pytest.mark.parametrize("path", [STATIC, ROUTERS])
def test_the_repo_carries_no_acme_address(path):
    found = EMAIL.findall(_text_raw(path))
    assert not found, f"{path.name} would commit an e-mail address: {found}"
