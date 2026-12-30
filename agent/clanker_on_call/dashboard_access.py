"""Authorize manual launches on a loopback listener or through Cloudflare Access."""

import asyncio
import re

import jwt

from clanker_on_call.config import SettingError, dashboard_url, get_setting


class DashboardAccess:
    def __init__(self, *, local=False):
        self.local = local
        self.keys = None
        if local:
            return
        team = get_setting("CLANKER_ACCESS_TEAM", "")
        self.audience = get_setting("CLANKER_ACCESS_AUD", "")
        self.origin = dashboard_url()
        if not team and not self.audience:
            return
        if not self.origin or not self.audience or not re.fullmatch(r"[a-z0-9-]{1,63}", team):
            raise SettingError("Set CLANKER_DASHBOARD_URL, CLANKER_ACCESS_TEAM and CLANKER_ACCESS_AUD together")
        self.issuer = f"https://{team}.cloudflareaccess.com"
        self.keys = jwt.PyJWKClient(self.issuer + "/cdn-cgi/access/certs", timeout=5)

    def available(self, request):
        if self.local:
            return (request.client is not None and request.client.host in {"127.0.0.1", "::1"}
                    and request.url.hostname in {"127.0.0.1", "localhost", "::1"})
        return bool(self.keys and request.headers.get("cf-access-jwt-assertion"))

    async def permits(self, request):
        return bool(await self.identity(request))

    async def identity(self, request):
        if not self.available(request):
            return None
        expected = f"{request.url.scheme}://{request.url.netloc}" if self.local else self.origin
        if request.headers.get("origin") != expected:
            return None
        if self.local:
            return "loopback"
        token = request.headers["cf-access-jwt-assertion"]
        try:
            if jwt.get_unverified_header(token).get("alg") != "RS256":
                return None
            key = await asyncio.to_thread(self.keys.get_signing_key_from_jwt, token)
            claims = jwt.decode(token, key.key, algorithms=["RS256"], audience=self.audience,
                       issuer=self.issuer, options={"require": ["exp", "sub"]})
        except (jwt.PyJWTError, OSError, ValueError, TypeError):
            return None
        return claims["sub"]
