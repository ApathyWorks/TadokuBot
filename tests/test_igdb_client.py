"""IGDB authentication, fallback, and cover safety without external services."""
import asyncio
from unittest.mock import AsyncMock

import aiohttp
import pytest

from lib import igdb_client, poster_client
from tests.test_poster_client import _FakeResponse as Response, _FakeSession as Session, _vndb_hit


@pytest.fixture(autouse=True)
def credentials(monkeypatch):
    monkeypatch.setenv('IGDB_CLIENT_ID', 'client')
    monkeypatch.setenv('IGDB_CLIENT_SECRET', 'secret')
    igdb_client._clients.clear()


def token():
    return Response(json_data={'access_token': 'token', 'expires_in': 3600})


def hit(**extra):
    return Response(json_data=[{'cover': {'image_id': 'co123'}, **extra}])


async def test_game_igdb_first_and_credentials_never_sent_to_cover():
    session = Session([token(), hit(), Response(body=b'COVER')])
    assert await poster_client.fetch_poster(session, ['game'], 'ゼルダの伝説') == b'COVER'
    auth, search, download = session.calls
    assert auth[2]['data'] == {'client_id': 'client', 'client_secret': 'secret', 'grant_type': 'client_credentials'}
    assert auth[2]['allow_redirects'] is False
    assert search[2]['headers']['Authorization'] == 'Bearer token'
    assert search[2]['headers']['Client-ID'] == 'client'
    assert 'ゼルダの伝説' in search[2]['data'].decode()
    assert download[1].endswith('/t_cover_big/co123.jpg')
    assert 'headers' not in download[2]


@pytest.mark.parametrize('endpoint', ['alternative_names', 'game_localizations'])
async def test_japanese_alias(endpoint):
    responses = [token(), Response(json_data=[])]
    if endpoint == 'game_localizations':
        responses.append(Response(json_data=[]))
    responses.append(Response(json_data=[{'game': {'cover': {'image_id': 'jp'}}}]))
    session = Session(responses)
    assert (await igdb_client.image_url(session, '逆転裁判')).endswith('/jp.jpg')
    assert session.calls[-1][1].endswith('/' + endpoint)
    assert 'where name ~ "逆転裁判";' in session.calls[-1][2]['data'].decode()


async def test_concurrent_lookups_share_token_and_expiry_renews():
    session = Session([token(), hit(), hit(), token(), hit()])
    results = await asyncio.gather(*(igdb_client.image_url(session, 'Game') for _ in range(2)))
    assert all(results)
    assert sum('oauth2' in call[1] for call in session.calls) == 1
    igdb_client._clients[session].expires = 0
    assert await igdb_client.image_url(session, 'Next')
    assert sum('oauth2' in call[1] for call in session.calls) == 2


async def test_401_refresh_once():
    session = Session([token(), Response(status=401), token(), hit()])
    assert await igdb_client.image_url(session, 'Game')
    assert len(session.calls) == 4
    session = Session([token(), Response(status=401), token(), Response(status=401)])
    assert await igdb_client.image_url(session, 'Game') is None
    assert await igdb_client.image_url(session, 'Other') is None
    assert len(session.calls) == 4


@pytest.mark.parametrize('status', [400, 401, 429, 500])
async def test_login_failure_cooldown(status):
    session = Session([Response(status=status)])
    assert await igdb_client.image_url(session, 'Game') is None
    assert await igdb_client.image_url(session, 'Other') is None
    assert len(session.calls) == 1


@pytest.mark.parametrize('data', [{}, [], {'access_token': 'x', 'expires_in': 'bad'}])
async def test_malformed_token(data):
    assert await igdb_client.image_url(Session([Response(json_data=data)]), 'Game') is None


async def test_missing_credentials_skip(monkeypatch):
    monkeypatch.delenv('IGDB_CLIENT_SECRET')
    session = Session([])
    assert await igdb_client.image_url(session, 'Game') is None
    assert not session.calls


async def test_erotic_and_explicit_nsfw_skip_other_providers():
    session = Session([token(), hit(themes=[42])])
    assert await poster_client.fetch_poster(session, ['game'], 'Game') == poster_client._nsfw_poster()
    session = Session([])
    assert await poster_client.fetch_poster(session, ['game', 'NSFW'], 'Game') == poster_client._nsfw_poster()
    assert not session.calls


async def test_game_fallback_order_on_miss():
    session = Session([token(), Response(json_data=[]), Response(json_data=[]), Response(json_data=[]),
                       Response(json_data=[]), _vndb_hit('https://cover/test.jpg'), Response(body=b'VN')])
    assert await poster_client.fetch_poster(session, ['game'], 'Game') == b'VN'
    assert 'steamcommunity.com' in session.calls[-3][1]
    assert 'api.vndb.org' in session.calls[-2][1]


async def test_provider_errors_still_fall_back(monkeypatch):
    igdb = AsyncMock(side_effect=aiohttp.ClientError())
    steam = AsyncMock(side_effect=asyncio.TimeoutError())
    vndb = AsyncMock(return_value='https://cover/test.jpg')
    monkeypatch.setattr(poster_client, '_igdb_image_url', igdb)
    monkeypatch.setattr(poster_client, '_steam_image_url', steam)
    monkeypatch.setattr(poster_client, '_vndb_image_url', vndb)
    assert await poster_client.fetch_poster(Session([Response(body=b'VN')]), ['game'], 'Game') == b'VN'
    igdb.assert_awaited_once()
    steam.assert_awaited_once()
    vndb.assert_awaited_once()


async def test_escape_title():
    session = Session([token(), hit()])
    assert await igdb_client.image_url(session, 'A "quote" \\ title')
    assert b'search "A \\"quote\\" \\\\ title";' in session.calls[1][2]['data']
