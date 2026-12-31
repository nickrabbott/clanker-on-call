#!/bin/sh
# Isolated local test. Only the build needs external network access.
set -eu
cd "$(dirname "$0")"
image=clanker-on-call:local-smoke
docker build -t "$image" -f Dockerfile ..
# Check the version used by Slack inside the built image before publishing.
if [ -n "${EXPECTED_RELEASE_TAG:-}" ]; then
    actual=$(docker run --rm --network none "$image" python -c \
        'from clanker_on_call.notifications.operations import release_version; print(release_version())')
    if [ "$actual" != "$EXPECTED_RELEASE_TAG" ]; then
        echo "Deployment version $actual does not match release tag $EXPECTED_RELEASE_TAG" >&2
        exit 1
    fi
fi
volume=$(docker volume create)
container=
# A settings file with dummy values, readable by the container's non-root user.
settings=$(mktemp -d)
chmod 755 "$settings"
cat > "$settings/clanker.toml" <<'TOML'
[clanker]
data_dir = "/data"
auto = false
[services.jellyfin]
host = "127.0.0.1"
api_key = { file = "jellyfin_api_key" }
[services.guide]
channels = ["1"]
include_xmltv = false
[services.ubuntu]
mcp_url = "http://127.0.0.1:8765/mcp"
mcp_token = { file = "vm_mcp_token" }
TOML
echo unused > "$settings/jellyfin_api_key"
echo unused > "$settings/vm_mcp_token"
chmod 644 "$settings"/*
cleanup() {
    if [ -n "$container" ]; then docker rm -f "$container" >/dev/null; fi
    docker volume rm "$volume" >/dev/null
    rm -rf "$settings"
}
trap cleanup EXIT
docker run --rm --network none -v "$volume:/data" "$image" chown 568:568 /data
for round in 1 2; do
    container=$(docker run -d --network none --user 568:568 --read-only --tmpfs /tmp \
        --cap-drop ALL --security-opt no-new-privileges:true -v "$volume:/data" \
        -v "$settings:/run/secrets:ro" -e CLANKER_CONFIG=/run/secrets/clanker.toml \
        "$image" python -m clanker_on_call serve)
    docker exec -i "$container" python - "$round" <<'PY' || { docker logs "$container"; exit 1; }
import json, sys, time
from urllib.request import urlopen

def get(path):
    with urlopen("http://127.0.0.1:8080" + path, timeout=2) as response:
        return response.read()

for _ in range(30):
    try:
        if len(json.loads(get("/api/status"))["samples"]) >= int(sys.argv[1]):
            break
    except OSError:
        pass
    time.sleep(1)
else:
    sys.exit("Dashboard did not record the expected rounds")
assert get("/healthz") == b"OK"
import re
page = get("/")
assert b"Clanker on Call" in page and get("/incidents") == get("/investigations") == page
for ext in ("js", "css"):
    asset = re.search(r'"/assets/[^"]+\.' + ext + r'"', page.decode())
    assert asset and get(asset.group()[1:-1])

PY
    docker rm -f "$container" >/dev/null
    container=
done
echo "Dashboard served and SQLite history survived container recreation."
