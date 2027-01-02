"""The Nginx Proxy Manager API reads the model may make, and the GET endpoints it may not.

Built from the description NPM 2.17.1 serves at GET /api/schema: every GET operation minus those
that return keys or tokens or call out. Paths are relative to /api. Each read lists the query parameters it
accepts. {name} matches one segment. To add a read, review it and add it here.
"""

# Path template: query parameters it accepts.
ALLOWED = {
    "/": (),
    "/audit-log": (),
    "/audit-log/{id}": (),
    "/logs/sources": (),
    "/logs/tail": ("type", "host_type", "host_id", "channel", "lines", "level", "search"),
    "/nginx/access-lists": ("expand",),
    "/nginx/access-lists/{listID}": (),
    "/nginx/certificates": ("expand",),
    "/nginx/certificates/dns-providers": (),
    "/nginx/certificates/{certID}": (),
    "/nginx/dead-hosts": ("expand",),
    "/nginx/dead-hosts/{hostID}": (),
    "/nginx/proxy-hosts": ("expand",),
    "/nginx/proxy-hosts/{hostID}": (),
    "/nginx/redirection-hosts": ("expand",),
    "/nginx/redirection-hosts/{hostID}": (),
    "/nginx/streams": ("expand",),
    "/nginx/streams/{streamID}": (),
    "/reports/hosts": (),
    "/settings": (),
    "/settings/{settingID}": (),
    "/users": ("expand",),
    "/users/{userID}": (),
    "/users/{userID}/2fa": (),
}

# GET operations that call out.
ACTIONS = {
    "/version/check": "asks GitHub for new versions",
}

# GET operations that return keys or tokens.
CREDENTIALS = {
    "/nginx/certificates/{certID}/download": "certificate private keys",
    "/tokens": "a new login token",
}

MEDIA = frozenset({"/schema"})
