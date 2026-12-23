#!/usr/bin/env bash
set -euo pipefail

# Set through /etc/clanker-on-call-mcp/env by install.sh.
: "${HDHOMERUN_IP:?}" "${XMLTV_MOUNT:?}"
MOUNT="$XMLTV_MOUNT"
OUTPUT="$MOUNT/xmltv.xml"

if ! mountpoint -q "$MOUNT"; then
  echo "ERROR - $MOUNT is not mounted"
  exit 1
fi

TMP=$(mktemp)
trap 'rm -f "$TMP"' EXIT

echo "fetching fresh DeviceAuth from $HDHOMERUN_IP"
KEY=$(curl -fsS --max-time 30 --retry 3 "http://${HDHOMERUN_IP}/discover.json" | jq -r .DeviceAuth)

if [[ -z "$KEY" || "$KEY" == "null" ]]; then
  echo "ERROR - failed to get DeviceAuth"
  exit 1
fi

echo "downloading guide data"
curl -fsS --compressed --max-time 120 --retry 3 \
  "https://api.hdhomerun.com/api/xmltv?DeviceAuth=${KEY}" -o "$TMP"

# Only replace the live guide with a complete XMLTV file that has listings.
python3 - "$TMP" <<'PY'
import sys
import xml.etree.ElementTree as ET

try:
    count = len(ET.parse(sys.argv[1]).getroot().findall("programme"))
except ET.ParseError as error:
    sys.exit(f"ERROR - guide is not valid XML: {error}")
if not count:
    sys.exit("ERROR - guide contains no programmes")
print(f"guide contains {count} programmes")
PY

# Copy into the existing file so its owner, mode and inode stay the same.
cat "$TMP" > "$OUTPUT"

echo "guide updated -> $OUTPUT"
