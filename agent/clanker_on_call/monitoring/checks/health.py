"""Check that a service is up."""


class JellyfinProbe:
    """Distinguish inconclusive HTTP or network failures from reported ill health."""

    name = "jellyfin"

    def __init__(self, client):
        self.client = client

    def check(self):
        evidence = self.client.probe_health()
        if evidence["healthy"] is None:
            raise RuntimeError(evidence.get("error", "Unrecognized health response"))
        return evidence["healthy"], f"{evidence['body']} · {evidence['duration_ms']} ms"
