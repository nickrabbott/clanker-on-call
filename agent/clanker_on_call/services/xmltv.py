"""Reader for the exported XMLTV guide file."""

import xml.etree.ElementTree as ET
from datetime import datetime


class XMLTVFile:
    def __init__(self, path):
        self.path = path

    def guide_ends(self, channels):
        """Map each channel number to when its listings end, or None if it has none."""
        try:
            root = ET.parse(self.path).getroot()
        except ET.ParseError as error:
            raise ValueError(f"{self.path} is not valid XML: {error}") from error

        # Several channel numbers can share one station ID, and so its listings.
        ids = {channel.findtext("lcn"): channel.get("id") for channel in root.iter("channel")}
        if missing := [number for number in channels if number not in ids]:
            raise ValueError(f"{self.path} has no channel {', '.join(missing)}")

        ends = {}
        for programme in root.iter("programme"):
            station = programme.attrib["channel"]
            stop = datetime.strptime(programme.attrib["stop"], "%Y%m%d%H%M%S %z")
            ends[station] = max(stop, ends.get(station, stop))
        return {number: ends.get(ids[number]) for number in channels}
