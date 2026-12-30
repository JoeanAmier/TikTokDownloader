import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from src.downloader import Downloader


def make_downloader(content_type):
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
    return downloader


@pytest.mark.parametrize("music_first", [True, False])
@pytest.mark.parametrize(
    "content_type, expected",
    [
        ("video/mp4", "Music/demo.v1.mp4"),
        ("application/octet-stream", "Music/demo.v1.mp4"),
        ("audio/mp4", "demo.v1.m4a"),
        ("audio/mpeg", "demo.v1.mp3"),
    ],
)
def test_music_preserves_video(tmp_path, content_type, expected, music_first):
    downloader = make_downloader(content_type)
    other_video = tmp_path / "demo.v1.music.mp4"
    other_video.write_bytes(b"other")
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
        assert tasks[0][4] == "123" and not tasks[1][4]
        if music_first:
            tasks.reverse()
        for task in tasks:
            assert await downloader.request_file(
                *task, count=SimpleNamespace(downloaded_video=set()), progress=Mock()
            )

    asyncio.run(run())
    assert (tmp_path / "demo.v1.mp4").read_bytes() == b"video"
    assert (tmp_path / expected).read_bytes() == b"music"
    assert other_video.read_bytes() == b"other"
    tasks.clear()
    downloader.download_music(**params)
    assert tasks == []


def test_standalone_mp4_keeps_collection_filename(tmp_path):
    downloader = make_downloader("video/mp4")
    downloader.root = tmp_path
    downloader.cache = tmp_path / "cache"
    downloader.cache.mkdir()
    downloader.music = False
    downloader.generate_music_name = Mock(return_value="track")
    downloader.general_progress_object = MagicMock()
    downloader.transcriber = SimpleNamespace(run=AsyncMock())
    item = {"id": "123", "download": "https://example.invalid/music"}
    asyncio.run(downloader.run_music([item]))
    assert (tmp_path / "Music" / "track.mp4").read_bytes() == b"music"


def test_quicktime_music_preserves_existing_mov(tmp_path):
    downloader = make_downloader("video/quicktime")
    video = tmp_path / "demo.v1.mov"
    video.write_bytes(b"video")
    cache = tmp_path / "cache"
    cache.mkdir()
    tasks = []
    params = dict(
        tasks=tasks,
        name="demo.v1",
        id_="123",
        item={"music_url": "https://example.invalid/music"},
        temp_root=cache / "demo.v1",
        actual_root=tmp_path / "demo.v1",
    )
    downloader.download_music(**params)
    assert asyncio.run(
        downloader.request_file(
            *tasks[0], count=SimpleNamespace(downloaded_video=set()), progress=Mock()
        )
    )
    assert video.read_bytes() == b"video"
    assert (tmp_path / "Music" / video.name).read_bytes() == b"music"
    tasks.clear()
    downloader.download_music(**params)
    assert tasks == []
