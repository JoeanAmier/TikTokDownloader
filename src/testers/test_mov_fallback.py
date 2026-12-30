import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.downloader import Downloader
from src.translation import _

MOV = b"\x00\x00\x00\x14ftypqt  \x00\x00\x00\x00qt  "
MP4 = b"\x00\x00\x00\x14ftypisom\x00\x00\x00\x00isom"


@pytest.mark.parametrize(
    "payload, content_type, position, expected",
    [
        (MOV, None, 0, "clip.mov"),
        (MOV, None, 9, "clip.mov"),
        (MP4, None, 0, "clip.mp4"),
        (b"short", None, 0, "clip.mp4"),
        (b"not-a-mov-ftypqt  ", None, 0, "clip.mp4"),
        (MOV, "video/mp4", 0, "clip.mp4"),
        (MOV, "video/quicktime", 0, "clip.mov"),
    ],
    ids=["mov", "resume", "mp4", "short", "wrong-offset", "explicit-mp4", "quicktime"],
)
def test_mov_fallback(tmp_path, payload, content_type, position, expected):
    async def chunks(size):
        for start in range(position, len(payload), size):
            yield payload[start : start + size]

    response = Mock(status_code=206 if position else 200, aiter_content=chunks)
    response.headers = {"Content-Length": str(len(payload) - position)}
    if position:
        response.headers["Content-Range"] = (
            f"bytes {position}-{len(payload) - 1}/{len(payload)}"
        )
    if content_type:
        response.headers["Content-Type"] = content_type
    downloader = Downloader.__new__(Downloader)
    downloader.client = SimpleNamespace(request=AsyncMock(return_value=response))
    downloader.headers = {}
    downloader.log = Mock()
    downloader.recorder = SimpleNamespace(update_id=AsyncMock())
    downloader.max_retry = downloader.max_size = 0
    downloader.chunk = 4
    downloader.truncate = 50
    cache = tmp_path / "cache"
    if position:
        cache.write_bytes(payload[:position])
    files = []
    assert asyncio.run(
        downloader.request_file(
            "https://example.invalid/video",
            cache,
            tmp_path / "clip.mp4",
            f"【{_('视频')}】clip",
            "123",
            "mp4",
            count=SimpleNamespace(downloaded_video=set()),
            progress=Mock(),
            transcription_files=files,
        )
    )
    assert files == [tmp_path / expected]
    assert files[0].read_bytes() == payload
    assert not cache.exists()
    downloader.log.warning.assert_not_called()


def test_unknown_content_type_still_warns():
    downloader = Downloader.__new__(Downloader)
    downloader.log = Mock()
    result = downloader._extract_content({"Content-Type": "video/unknown"}, "mp4")
    assert result == (0, "mp4")
    downloader.log.warning.assert_called_once()


@pytest.mark.parametrize("live", [True, False])
def test_existing_mov_skips_download_without_record(tmp_path, live):
    downloader = Downloader.__new__(Downloader)
    downloader.log = Mock()
    downloader.recorder = SimpleNamespace(has_id=AsyncMock(return_value=False))
    existing = tmp_path / ("clip_1.mov" if live else "clip.mov")
    existing.write_bytes(MOV)
    tasks, skipped = [], set()
    params = {
        "tasks": tasks,
        "name": "clip",
        "id_": "123",
        "skipped": skipped,
        "temp_root": tmp_path / "cache" / "clip",
        "actual_root": tmp_path / "clip",
    }
    if live:
        asyncio.run(
            downloader.download_image(
                **params,
                suffix="mp4",
                type_=_("实况"),
                item={"downloads": ["first", "second"]},
            )
        )
        assert [task[2] for task in tasks] == [tmp_path / "clip_2.mp4"]
    else:
        asyncio.run(downloader.download_video(**params, item={"downloads": "video"}))
        assert tasks == []
    assert skipped == {"123"}
    assert existing.read_bytes() == MOV


def test_response_without_video_payload_does_not_override_known_suffix(tmp_path):
    cache, actual = tmp_path / "cache", tmp_path / "clip.mp4"
    cache.write_bytes(MOV)
    response = Mock(status_code=416, headers={})
    assert asyncio.run(Downloader._media_target(cache, actual, response)) == actual
