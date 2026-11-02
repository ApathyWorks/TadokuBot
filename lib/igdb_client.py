"""Optional IGDB covers using Twitch application credentials (never user login)."""

import asyncio
import json
import os
import re
import time
from weakref import WeakKeyDictionary

import aiohttp

_TIMEOUT = aiohttp.ClientTimeout(total=8)
_clients = WeakKeyDictionary()


class _Client:
    def __init__(self, credentials):
        self.credentials = credentials
        self.lock = asyncio.Lock()
        self.token = None
        self.expires = 0
        self.next_request = 0
        self.retry_at = 0

    async def _login(self, session):
        async with session.post(
            "https://id.twitch.tv/oauth2/token",
            data={"client_id": self.credentials[0], "client_secret": self.credentials[1],
                  "grant_type": "client_credentials"},
            timeout=_TIMEOUT, allow_redirects=False,
        ) as response:
            if response.status != 200:
                self.retry_at = time.monotonic() + 60
                return False
            data = await response.json()
        token = data.get("access_token")
        lifetime = float(data.get("expires_in", 0))
        if not isinstance(token, str) or not token or lifetime <= 0:
            self.retry_at = time.monotonic() + 60
            return False
        self.token = token
        self.expires = time.monotonic() + lifetime - min(60, lifetime / 10)
        return True

    async def query(self, session, endpoint, query):
        # Serialize authentication and requests across simultaneous log cards.
        # Spacing stays below IGDB's four requests/second application limit.
        async with self.lock:
            if time.monotonic() < self.retry_at:
                return None
            for attempt in range(2):
                if not self.token or time.monotonic() >= self.expires:
                    if not await self._login(session):
                        return None
                await asyncio.sleep(max(0, self.next_request - time.monotonic()))
                self.next_request = time.monotonic() + 0.26
                async with session.post(
                    f"https://api.igdb.com/v4/{endpoint}", data=query.encode("utf-8"),
                    headers={"Client-ID": self.credentials[0],
                             "Authorization": f"Bearer {self.token}",
                             "Content-Type": "text/plain; charset=utf-8"},
                    timeout=_TIMEOUT, allow_redirects=False,
                ) as response:
                    if response.status == 401:
                        self.token = None
                        if attempt == 0:
                            continue
                    if response.status != 200:
                        self.retry_at = time.monotonic() + 60
                        return None
                    data = await response.json()
                    return data if isinstance(data, list) else None


def _cover(game):
    if not isinstance(game, dict):
        return None
    # IGDB documents theme 42 as erotic. Preserve the poster client's sentinel.
    if 42 in (game.get("themes") or []):
        return "nsfw"
    cover = game.get("cover") or {}
    image_id = cover.get("image_id") if isinstance(cover, dict) else None
    if isinstance(image_id, str) and re.fullmatch(r"[A-Za-z0-9_-]+", image_id):
        return f"https://images.igdb.com/igdb/image/upload/t_cover_big/{image_id}.jpg"
    return None


async def image_url(session, title):
    """Search all platforms, including Japanese alternative/localized names."""
    credentials = (os.getenv("IGDB_CLIENT_ID", "").strip(),
                   os.getenv("IGDB_CLIENT_SECRET", "").strip())
    if not all(credentials):
        return None
    client = _clients.get(session)
    if client is None or client.credentials != credentials:
        client = _clients[session] = _Client(credentials)
    quoted = json.dumps(title, ensure_ascii=False)
    try:
        rows = await client.query(session, "games",
                                  f"search {quoted}; fields cover.image_id,themes; limit 1;")
        if rows is None:
            return None
        if rows and (cover := _cover(rows[0])):
            return cover
        # Explicit alias lookups also cover Japanese names absent from the main
        # search index. No platform filter: console exclusives are welcome.
        for endpoint in ("alternative_names", "game_localizations"):
            rows = await client.query(
                session, endpoint,
                f"where name ~ {quoted}; fields game.cover.image_id,game.themes; limit 1;",
            )
            if rows is None:
                return None
            if rows and isinstance(rows[0], dict) and (cover := _cover(rows[0].get("game"))):
                return cover
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError, AttributeError):
        # No exception details: upstream errors can contain authentication data.
        client.retry_at = time.monotonic() + 60
    return None
