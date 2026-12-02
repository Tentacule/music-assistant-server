"""Tests for the video of the music videos, served to the clients (fork)."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestClient, TestServer
from music_assistant_models.enums import MediaType, StreamType
from music_assistant_models.errors import UnsupportedFeaturedException
from music_assistant_models.media_items import (
    AudioFormat,
    MusicVideo,
    ProviderMapping,
    VideoMetadata,
)
from music_assistant_models.streamdetails import StreamDetails

from music_assistant.controllers.music.media.music_video_playback import (
    HLS_MASTER_NAME,
    MUSIC_VIDEO_ROUTE_PREFIX,
    MusicVideoPlayback,
    MusicVideoSourceKind,
)
from music_assistant.controllers.webserver.helpers.auth_middleware import current_client_id
from music_assistant.controllers.webserver.helpers.login_flow import AuthTransport
from music_assistant.models.music_provider import MusicProvider

BASE_URL = "http://ma.local:8095"


def _music_video(provider: str = "library", web_playable: bool = True) -> MusicVideo:
    """Return a music video served by the filesystem provider."""
    return MusicVideo(
        item_id="1" if provider == "library" else "Clips/clip.mp4",
        provider=provider,
        name="Clip",
        provider_mappings={
            ProviderMapping(
                item_id="Clips/clip.mp4",
                provider_domain="filesystem_local",
                provider_instance="filesystem_local--1",
            )
        },
        video_metadata=VideoMetadata(video_codec="h264", web_playable=web_playable),
    )


def _playback(path: str, stream_type: StreamType = StreamType.LOCAL_FILE) -> MusicVideoPlayback:
    """Return the playback of a server whose provider streams the given path."""
    provider = MagicMock(spec=MusicProvider)
    provider.get_stream_details = AsyncMock(
        return_value=StreamDetails(
            provider="filesystem_local--1",
            item_id="Clips/clip.mp4",
            audio_format=AudioFormat(),
            media_type=MediaType.MUSIC_VIDEO,
            stream_type=stream_type,
            path=path,
        )
    )
    mass = MagicMock()
    mass.get_provider = MagicMock(return_value=provider)
    mass.webserver.base_url = BASE_URL
    mass.webserver.external_url = None
    mass.webserver.clients = set()
    return MusicVideoPlayback(mass)


async def _client(playback: MusicVideoPlayback) -> TestClient[web.Request, web.Application]:
    """Return a test client of an app serving the music video route."""
    app = web.Application()
    app.router.add_get(f"{MUSIC_VIDEO_ROUTE_PREFIX}{{tail:.*}}", playback.handle_request)
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


@pytest.mark.asyncio
async def test_an_mp4_file_is_served_as_it_is(tmp_path: Path) -> None:
    """An MP4 file gets a URL of its own, which supports range requests for seeking."""
    video_file = tmp_path / "clip.mp4"
    video_file.write_bytes(b"0123456789")
    playback = _playback(str(video_file))

    info = await playback.video_url(_music_video())

    assert info.kind == MusicVideoSourceKind.FILE
    assert info.seekable
    assert info.url.startswith(f"{BASE_URL}{MUSIC_VIDEO_ROUTE_PREFIX}")
    playback.mass.webserver.register_dynamic_route.assert_called_once()
    client = await _client(playback)
    try:
        path = info.url.removeprefix(BASE_URL)
        response = await client.get(path, headers={"Range": "bytes=2-4"})
        assert response.status == 206
        assert await response.read() == b"234"
        assert response.headers["Content-Type"] == "video/mp4"
        assert (await client.get(f"{MUSIC_VIDEO_ROUTE_PREFIX}unknown")).status == 404
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_an_expired_url_no_longer_works(tmp_path: Path) -> None:
    """A URL past its lifetime is refused."""
    video_file = tmp_path / "clip.mp4"
    video_file.write_bytes(b"x")
    playback = _playback(str(video_file))
    info = await playback.video_url(_music_video())
    for served in playback._served.values():
        served.expires_at = 0
    client = await _client(playback)
    try:
        assert (await client.get(info.url.removeprefix(BASE_URL))).status == 404
    finally:
        await client.close()


_MASTER_PLAYLIST = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=3000000,RESOLUTION=1280x720
720/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=6000000,RESOLUTION=1920x1080
{origin}/video/1080/index.m3u8
"""
_MEDIA_PLAYLIST = """#EXTM3U
#EXT-X-TARGETDURATION:4
#EXT-X-MAP:URI="init.mp4"
#EXTINF:4.0,
seg0.ts?token=secret
#EXTINF:4.0,
seg1.ts?token=secret
#EXT-X-ENDLIST
"""


async def _music_service_cdn() -> TestServer:
    """Return a server standing for the CDN of a music service."""

    async def playlist(request: web.Request) -> web.Response:
        text = _MASTER_PLAYLIST if request.path.endswith("master.m3u8") else _MEDIA_PLAYLIST
        origin = f"http://{request.host}"
        return web.Response(text=text.format(origin=origin), content_type="application/x-mpegurl")

    async def segment(request: web.Request) -> web.Response:
        if request.match_info["name"] == "seg1.ts":
            raise web.HTTPForbidden
        assert request.query["token"] == "secret"
        return web.Response(body=b"segment-bytes", content_type="video/mp2t")

    app = web.Application()
    app.router.add_get("/video/master.m3u8", playlist)
    app.router.add_get("/video/{variant}/index.m3u8", playlist)
    app.router.add_get("/video/{variant}/{name}", segment)
    server = TestServer(app)
    await server.start_server()
    return server


@pytest.mark.asyncio
async def test_a_music_service_hls_stream_is_relayed_by_the_server() -> None:
    """The client reads the HLS stream through the server, never from the music service."""
    cdn = await _music_service_cdn()
    origin = str(cdn.make_url("")).rstrip("/")
    playback = _playback(f"{origin}/video/master.m3u8", StreamType.HLS)
    playback.mass.http_session = ClientSession()
    client = await _client(playback)
    try:
        info = await playback.video_url(_music_video(web_playable=False))

        assert info.kind == MusicVideoSourceKind.HLS
        assert info.url.startswith(f"{BASE_URL}{MUSIC_VIDEO_ROUTE_PREFIX}")
        assert info.url.endswith(f"/{HLS_MASTER_NAME}")
        assert info.expires_at > 0
        assert not info.web_playable
        base = info.url.removeprefix(BASE_URL).removesuffix(HLS_MASTER_NAME)

        response = await client.get(f"{base}{HLS_MASTER_NAME}")
        assert response.status == 200
        assert response.content_type == "application/vnd.apple.mpegurl"
        master = await response.text()
        assert origin not in master
        assert "0.m3u8" in master
        assert "1.m3u8" in master

        media = await (await client.get(f"{base}0.m3u8")).text()
        assert origin not in media
        assert "secret" not in media
        assert 'URI="2.mp4"' in media
        assert "3.ts" in media
        # a playlist read again keeps the names it had
        assert await (await client.get(f"{base}0.m3u8")).text() == media

        segment = await client.get(f"{base}3.ts")
        assert segment.status == 200
        assert await segment.read() == b"segment-bytes"
        assert segment.headers["Content-Type"] == "video/mp2t"

        assert (await client.get(f"{base}4.ts")).status == 502
        assert (await client.get(f"{base}99.ts")).status == 404
        assert (await client.get(f"{base}../x")).status == 404
    finally:
        await client.close()
        await playback.mass.http_session.close()
        await cdn.close()


@pytest.mark.asyncio
async def test_a_relayed_hls_stream_expires() -> None:
    """A relayed stream past the lifetime of the music service URL is refused."""
    playback = _playback("https://cdn.example.com/video/master.m3u8", StreamType.HLS)
    info = await playback.video_url(_music_video())
    for served in playback._served.values():
        served.expires_at = 0
    client = await _client(playback)
    try:
        assert (await client.get(info.url.removeprefix(BASE_URL))).status == 404
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_stream_without_a_path_can_not_be_shown() -> None:
    """A custom stream has no video a client can read."""
    playback = _playback("", StreamType.CUSTOM)

    with pytest.raises(UnsupportedFeaturedException):
        await playback.video_url(_music_video())


@pytest.mark.asyncio
async def test_the_provider_copy_is_asked_for_a_library_item(tmp_path: Path) -> None:
    """A library music video is read from the provider mapping that serves it."""
    video_file = tmp_path / "clip.mp4"
    video_file.write_bytes(b"x")
    playback = _playback(str(video_file))

    await playback.video_url(_music_video())

    playback.mass.get_provider.assert_called_with("filesystem_local--1")
    provider = playback.mass.get_provider.return_value
    provider.get_stream_details.assert_awaited_once_with("Clips/clip.mp4", MediaType.MUSIC_VIDEO)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
@pytest.mark.asyncio
async def test_an_mkv_file_is_remuxed_without_its_audio(tmp_path: Path) -> None:
    """An MKV file is streamed as fragmented MP4 from the asked position, video only."""
    video_file = tmp_path / "clip.mkv"
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "testsrc=duration=4:size=160x120:rate=10",
        "-f",
        "lavfi",
        "-i",
        "sine=duration=4",
        "-c:v",
        "mpeg4",
        "-c:a",
        "aac",
        str(video_file),
    )
    assert await proc.wait() == 0
    playback = _playback(str(video_file))

    info = await playback.video_url(_music_video())

    assert info.kind == MusicVideoSourceKind.REMUX
    assert not info.seekable
    client = await _client(playback)
    try:
        response = await client.get(f"{info.url.removeprefix(BASE_URL)}?start=1")
        assert response.status == 200
        assert response.headers["Content-Type"] == "video/mp4"
        body = await response.read()
        assert body[4:8] == b"ftyp"
        assert b"soun" not in body
        assert (await client.get(f"{info.url.removeprefix(BASE_URL)}?start=x")).status == 400
    finally:
        await client.close()


def _connected_client(
    playback: MusicVideoPlayback,
    host: str,
    *,
    scheme: str = "http",
    forwarded_base_url: str | None = None,
    transport: AuthTransport = AuthTransport.DIRECT,
) -> None:
    """Connect a websocket client that reached the server by the given host, as the caller."""
    client = MagicMock()
    client.client_id = "client-1"
    client.request_host = host
    client.request.host = host
    client.request.scheme = scheme
    client.base_url = forwarded_base_url
    client.auth_transport = transport
    playback.mass.webserver.clients = {client}
    current_client_id.set("client-1")


@pytest.mark.parametrize(
    ("host", "forwarded_base_url", "transport", "expected"),
    [
        # through the external address: the external URL, in HTTPS
        ("music.example.net", None, AuthTransport.DIRECT, "https://music.example.net"),
        # over Remote Access: the external URL
        ("gateway", None, AuthTransport.REMOTE, "https://music.example.net"),
        # a reverse proxy that says where it was reached
        (
            "10.0.0.2:8095",
            "https://other.example.net",
            AuthTransport.DIRECT,
            "https://other.example.net",
        ),
        # on the LAN, the address the client used, not the configured base URL
        ("192.168.1.6:8095", None, AuthTransport.DIRECT, "http://192.168.1.6:8095"),
    ],
)
@pytest.mark.asyncio
async def test_the_video_url_is_on_the_address_the_client_reached_the_server_by(
    host: str, forwarded_base_url: str | None, transport: AuthTransport, expected: str
) -> None:
    """A client gets the video on the address it reaches the server by."""
    playback = _playback("https://cdn.example.com/video/master.m3u8", StreamType.HLS)
    playback.mass.webserver.external_url = "https://music.example.net"
    _connected_client(playback, host, forwarded_base_url=forwarded_base_url, transport=transport)
    try:
        info = await playback.video_url(_music_video())
    finally:
        current_client_id.set(None)

    assert info.url.startswith(f"{expected}{MUSIC_VIDEO_ROUTE_PREFIX}")
