import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.downloader import Downloader


@pytest.mark.parametrize("music_first", [True, False])
@pytest.mark.parametrize(
    "content_type, expected",
    [
        ("video/mp4", "demo.v1.music.mp4"),
        ("application/octet-stream", "demo.v1.music.mp4"),
        ("audio/mp4", "demo.v1.m4a"),
        ("audio/mpeg", "demo.v1.mp3"),
    ],
)
def test_music_preserves_video(tmp_path, content_type, expected, music_first):
    async def request(method, url, **kwargs):
        is_music = url.endswith("/music")

        async def chunks(_size):
            yield b"music" if is_music else b"video"

        response = Mock(status_code=200, aiter_content=chunks)
        response.headers = {
            "Content-Type": content_type if is_music else "video/mp4",
            "Content-Length": "5",
        }
        return response

    downloader = Downloader.__new__(Downloader)
    downloader.client = SimpleNamespace(request=request)
    downloader.headers = {}
    downloader.log = Mock()
    downloader.recorder = SimpleNamespace(
        update_id=AsyncMock(), has_id=AsyncMock(return_value=False)
    )
    downloader.max_retry = downloader.max_size = 0
    downloader.chunk = 1024
    downloader.truncate = 50
    downloader.music = True

    cache = tmp_path / "cache"
    cache.mkdir()
    tasks = []
    params = {
        "tasks": tasks,
        "name": "demo.v1",
        "id_": "123",
        "item": {
            "downloads": "https://example.invalid/video",
            "music_url": "https://example.invalid/music",
        },
        "temp_root": cache / "demo.v1",
        "actual_root": tmp_path / "demo.v1",
    }

    async def run():
        await downloader.download_video(**params, skipped=set())
        downloader.download_music(**params)
        assert len(tasks) == 2
        if music_first:
            tasks.reverse()
        for task in tasks:
            assert await downloader.request_file(
                *task, count=SimpleNamespace(downloaded_video=set()), progress=Mock()
            )

    asyncio.run(run())
    assert (tmp_path / "demo.v1.mp4").read_bytes() == b"video"
    assert (tmp_path / expected).read_bytes() == b"music"
    tasks.clear()
    downloader.download_music(**params)
    assert tasks == []
