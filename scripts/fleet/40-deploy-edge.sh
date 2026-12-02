#!/usr/bin/env bash
# 40-deploy-edge.sh — put configs/traefik onto LXC 106, validate it there, restart traefik.
# Runs on the laptop, over ssh to pve3.
#
# WHY pct AND NOT PYINFRA.  The edge container has no sshd by design — the box that holds the fleet's
# TLS keys listens on 80 and 443 and nothing else — so it is administered the way CT 150 already is.
#
# WHY THE UNIT IS READ BEFORE ANYTHING IS WRITTEN.  The installer owns traefik.service. If its
# ExecStart points at a different file than the one we push, traefik comes back healthy and running
# the installer's defaults — dashboard included — and nothing in our YAML says otherwise. Refusing
# here is cheaper than discovering that from a CT log.
#
# WHY validate BEFORE restart.  A bad static config does not fail the push; it fails the service, and
# the failure is a dead fleet HTTPS an hour later rather than a config that never landed.
set -euo pipefail

# The house idiom `CDPATH= cd` makes this `cd` immune to a hostile CDPATH. shellcheck reads
# the empty assignment prefix as `VAR= cmd` and warns SC1007 about a space that is not there.
# shellcheck disable=SC1007
REPO=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
# shellcheck source=/dev/null
source "$REPO/configs/pins.env"

WITH_ROUTERS=0; STAGING=0; DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --with-routers) WITH_ROUTERS=1 ;;
    --staging) STAGING=1 ;;
    --dry-run) DRY_RUN=1 ;;
    *) echo "usage: ${0##*/} [--with-routers] [--staging] [--dry-run]" >&2; exit 2 ;;
  esac
done

STATIC=/etc/traefik/traefik.yml
# Absolute: `pct exec` runs with a PATH that does not include /usr/local/bin, so a bare `traefik` is not found.
TRAEFIK_BIN=/usr/local/bin/traefik
DYNAMIC_DIR=/etc/traefik/dynamic
RENDERED="$REPO/build/edge/traefik.yml"
ACME_EMAIL_SOURCE="CT 150:/root/acme-email"
ACME_PROD=https://acme-v02.api.letsencrypt.org/directory
ACME_STAGING=https://acme-staging-v02.api.letsencrypt.org/directory

exec_on_edge() { ssh "$PVE_HOST" pct exec "$VMID_TRAEFIK" -- "$@"; }

if ((DRY_RUN)); then
  echo "would run on $PVE_HOST:"
  echo "  read $ACME_EMAIL_SOURCE (CT 150:/root/acme-email)"
  echo "  render configs/traefik/traefik.yml -> $RENDERED (caServer: $([[ $STAGING == 1 ]] && echo staging || echo production))"
  echo "  pct exec $VMID_TRAEFIK -- systemctl cat traefik | grep ExecStart   # must read $STATIC"
  echo "  scp rendered config + routers -> $PVE_HOST:/var/tmp/, then pct push into $VMID_TRAEFIK, then rm"
  echo "  pct push $VMID_TRAEFIK /var/tmp/edge-traefik.yml $STATIC"
  ((WITH_ROUTERS)) || echo "  rm $DYNAMIC_DIR/routers.yml, if present   # no --with-routers means no published route"
  echo "  systemctl restart traefik; if it is not active 2s later, restore the previous config and fail"
  echo "  pct exec $VMID_TRAEFIK -- systemctl restart traefik"
  exit 0
fi

# The address is read raw and stripped here (the nested-ssh trap in AGENTS.md). Empty is a refusal:
# Let's Encrypt sends expiry and account-recovery mail to it, so an account made without one is not
# recoverable by the person who owns it.
ACME_EMAIL=$(ssh "$PVE_HOST" pct exec 150 cat /root/acme-email | tr -d '\r\n[:space:]')
if [[ -z "$ACME_EMAIL" ]]; then
  echo "40-deploy-edge.sh: CT 150:/root/acme-email is missing, empty, or unreadable." >&2
  echo "  Write the address there (one line, chmod 600) — it is deliberately not in the repo." >&2
  exit 1
fi

mkdir -p "$REPO/build/edge"
ACME_EMAIL="$ACME_EMAIL" envsubst '${ACME_EMAIL}' < "$REPO/configs/traefik/traefik.yml" > "$RENDERED"
if ((STAGING)); then
  # Staging first: a production issuance against a misconfigured resolver spends a rate limit that is
  # per registrable domain per week.
  sed "s#$ACME_PROD#$ACME_STAGING#" "$RENDERED" > "$RENDERED.tmp" && mv "$RENDERED.tmp" "$RENDERED"
fi

UNIT=$(ssh "$PVE_HOST" pct exec "$VMID_TRAEFIK" -- systemctl cat traefik)
if grep -o -- '--configFile=[^ ]*' <<<"$UNIT" | grep -qv "$STATIC"; then
  echo "40-deploy-edge.sh: traefik.service reads a different config file than $STATIC." >&2
  grep -o -- '--configFile=[^ ]*' <<<"$UNIT" >&2
  echo "  Point the unit at $STATIC (or this script at it) rather than pushing into a file traefik" >&2
  echo "  ignores — a healthy traefik running the installer's defaults is worse than a broken deploy." >&2
  exit 1
fi

# pct push reads a path on pve3, not on the laptop, so the rendered config is staged there first and
# removed afterwards — it is the only copy of the ACME address outside CT 150 and the edge itself.
exec_on_edge mkdir -p "$DYNAMIC_DIR"
scp -q "$RENDERED" "${PVE_HOST}:/var/tmp/edge-traefik.yml"
if ((WITH_ROUTERS)); then
  scp -q "$REPO/configs/traefik/dynamic/routers.yml" "${PVE_HOST}:/var/tmp/edge-routers.yml"
  ssh "$PVE_HOST" pct push "$VMID_TRAEFIK" /var/tmp/edge-routers.yml "$DYNAMIC_DIR/routers.yml"
else
  # Without this the flag is not reversible: routers.yml is git-owned, its presence means "published",
  # and a deploy that omits it would silently leave every route — including the IdP — serving.
  if exec_on_edge test -f "$DYNAMIC_DIR/routers.yml"; then
    echo "removing $DYNAMIC_DIR/routers.yml — every route in it stops being published (certs are kept)"
    exec_on_edge rm -f "$DYNAMIC_DIR/routers.yml"
  fi
fi
ssh "$PVE_HOST" pct push "$VMID_TRAEFIK" /var/tmp/edge-traefik.yml "$STATIC"
ssh "$PVE_HOST" rm -f /var/tmp/edge-traefik.yml /var/tmp/edge-routers.yml
# The rendered file carries the ACME address, and traefik runs as an unprivileged user, so the group
# is the service account and "other" gets nothing.
exec_on_edge chown root:traefik "$STATIC"
exec_on_edge chmod 640 "$STATIC"
if ((WITH_ROUTERS)); then
  ssh "$PVE_HOST" pct push "$VMID_TRAEFIK" "$REPO/configs/traefik/dynamic/routers.yml" "$DYNAMIC_DIR/routers.yml"
fi

# traefik 3.8's CLI ships only `version` and `healthcheck` — there is no `validate` subcommand — so
# the check is a real start. A bad config would otherwise loop the unit silently under Restart=always,
# and fleet-wide HTTPS is not how that announces itself: the previous config is kept, and a unit that
# is not active a moment later gets it back.
exec_on_edge cp -a "$STATIC" "$STATIC.prev" 2>/dev/null || true
exec_on_edge systemctl restart traefik || true
sleep 2
if [[ "$(exec_on_edge systemctl is-active traefik | tail -1)" != "active" ]]; then
  echo "40-deploy-edge.sh: traefik did not come up with the new config; restoring the previous one." >&2
  if exec_on_edge test -f "$STATIC.prev"; then
    exec_on_edge cp -a "$STATIC.prev" "$STATIC"
    exec_on_edge systemctl restart traefik || true
  fi
  echo "--- last journal lines ---" >&2
  exec_on_edge journalctl -u traefik -n 20 --no-pager
  exit 1
fi
exec_on_edge systemctl is-active traefik
echo "--- listening (must be 80 and 443 only) ---"
exec_on_edge ss -tlnp
echo "--- version (keep pins.env's TRAEFIK_VERSION honest) ---"
exec_on_edge "$TRAEFIK_BIN" version
