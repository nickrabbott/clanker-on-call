"""Provision a dedicated ChatGPT login for an existing First Watch container."""

import json
import re
import shlex
import subprocess
import uuid

import httpx2 as httpx

from clanker_on_call.providers import chatgpt

# Run inside the deployed image as its configured user. Only the host ID and
# registration ID may travel back to the Mac. Tokens travel over SSH stdin.
_REMOTE = """
import json, sys, uuid
from pathlib import Path
from clanker_on_call.providers import chatgpt as auth
from clanker_on_call.config import model_provider, get_setting

mounted = any(line.split()[4] == '/auth' for line in Path('/proc/self/mountinfo').read_text().splitlines())
if (auth.path() != Path('/auth/session.json') or not mounted
        or model_provider() != 'openai' or not get_setting('OPENAI_MODEL')):
    sys.exit(10)
with auth.session() as (record, client):
    if not record:
        record = {'host': 'urn:uuid:' + str(uuid.uuid4())}
        auth.save(record)
    if set(record) - {'host', 'client_id'}:
        sys.exit(11)
    if sys.argv[1] == 'prepare':
        print(json.dumps(record))
    else:
        incoming = json.load(sys.stdin)
        if (any(incoming.get(k) != v for k, v in record.items())
                or not all(incoming.get(k) for k in ('access','refresh','client_id','sub','expires'))
                or auth.DIRECT not in incoming.get('scope','').split()):
            sys.exit(12)
        auth.save(incoming)

if sys.argv[1] == 'install':
    try:
        import httpx2
        response = httpx2.get(auth.API + '/models', timeout=15,
            headers={'Authorization': 'Bearer ' + auth.access_token()})
        models = response.raise_for_status().json()['models']
        if not any(m.get('slug') == get_setting('OPENAI_MODEL') for m in models):
            sys.exit(14)
    except Exception:
        sys.exit(13)
"""


def remote(host: str, action: str, payload: bytes = b"") -> bytes:
    if not re.fullmatch(r"(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*@)?[a-zA-Z0-9][a-zA-Z0-9.-]*", host):
        raise chatgpt.AuthError("Expected an SSH hostname or user@hostname.")
    # Use a POSIX shell even when the TrueNAS login shell is zsh.
    script = """set -e
ids=$(docker ps -q --filter label=com.docker.compose.service=clanker-on-call)
set -- $ids
[ "$#" = 1 ] || exit 9
exec docker exec -i "$1" python -c """ + shlex.quote(_REMOTE) + " " + shlex.quote(action)
    try:
        result = subprocess.run(
            ["ssh", "-T", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10",
             host, "sh -c " + shlex.quote(script)],
            input=payload, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120,
        )
    except subprocess.TimeoutExpired:
        raise chatgpt.AuthError("SSH timed out. Check auth status in the container.") from None
    errors = {
        9: "Expected exactly one running clanker-on-call Compose service.",
        10: "Verify the /auth mount, OpenAI settings and CLANKER_AUTO=false.",
        11: "Remote session already exists. Refusing to overwrite it. Check auth status.",
        12: "Remote registration changed. No credentials written.",
        13: "Session saved. Model lookup failed. Run models list inside the container.",
        14: "Session saved. Configured model absent from catalog. Check OPENAI_MODEL.",
        255: "SSH failed. Check the known host key and SSH login.",
    }
    if result.returncode:
        raise chatgpt.AuthError(errors.get(result.returncode,
            "Remote command failed. Check /auth permissions and container auth status."))
    return result.stdout


def provision(host: str) -> int:
    record = json.loads(remote(host, "prepare"))
    if (not isinstance(record, dict) or set(record) - {"host", "client_id"}
            or uuid.UUID(record["host"]).urn != record["host"]):
        raise chatgpt.AuthError("Unexpected remote host identity.")
    print(f"Signing in for {host}. Keep this terminal open through the second SSH connection.")
    with httpx.Client(timeout=15) as client:
        chatgpt.sign_in(record, client)
    remote(host, "install", json.dumps(record).encode())
    print("Remote session saved and configured model found.", chatgpt.USAGE)
    return 0
