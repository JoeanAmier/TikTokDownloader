import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from curl_cffi.requests.exceptions import RequestException

from src.downloader.download import Downloader


@pytest.fixture
def downloader(tmp_path):
    d = Downloader.__new__(Downloader)
    d.static_cover = d.dynamic_cover = True
    d.transcriber = SimpleNamespace(run=AsyncMock())
    d.headers = {}
    d.log = Mock()
    d.client = SimpleNamespace(request=AsyncMock())
    d.recorder = SimpleNamespace(
        has_id=AsyncMock(return_value=True),
        update_id=AsyncMock(),
        delete_id=AsyncMock(),
    )
    d.max_retry = d.max_size = 0
    d.chunk, d.truncate = 1024, 50
    d.cache = tmp_path / "cache"
    d.cache.mkdir()
    return d


def queue(d, root, static="still", dynamic="motion"):
    tasks = []
    d.download_cover(
        tasks,
        "v.1",
        "123",
        {"static_cover": static, "dynamic_cover": dynamic},
        d.cache / "v.1",
        root / "v.1",
    )
    return tasks


def fetch(d, root, content_type, fail=False):
    async def request(_method, url, **kwargs):
        async def chunks(_size):
            await asyncio.sleep(0)
            if fail:
                raise RequestException("offline")
            yield url.encode()

        response = Mock(status_code=200)
        response.headers = {
            "Content-Type": content_type,
            "Content-Length": str(len(url)),
        }
        response.aiter_content = chunks
        return response

    d.client.request.side_effect = request
    asyncio.run(
        d.downloader_chart(
            queue(d, root),
            SimpleNamespace(),
            MagicMock(),
            semaphore=asyncio.Semaphore(2),
        )
    )


@pytest.mark.parametrize(
    "content_type,static,dynamic",
    [
        ("image/jpeg", "v.1.jpeg", "Covers/v.1_dynamic.jpeg"),
        ("Image/JPEG; charset=binary", "v.1.jpeg", "Covers/v.1_dynamic.jpeg"),
        ("image/webp", "Covers/v.1_static.webp", "v.1.webp"),
        ("image/png", "v.1.png", "Covers/v.1_dynamic.png"),
        ("application/octet-stream", "v.1.jpeg", "v.1.webp"),
    ],
)
def test_same_type_covers_stay_separate_and_skip_on_retry(
    tmp_path, downloader, content_type, static, dynamic
):
    video = tmp_path / "v.1.mp4"
    video.write_bytes(b"video")
    fetch(downloader, tmp_path, content_type)
    assert (tmp_path / static).read_bytes() == b"still"
    assert (tmp_path / dynamic).read_bytes() == b"motion"
    assert video.read_bytes() == b"video"
    assert not queue(downloader, tmp_path)
    (tmp_path / dynamic).unlink()
    assert [task[0] for task in queue(downloader, tmp_path)] == ["motion"]
    downloader.recorder.update_id.assert_not_awaited()
    downloader.recorder.delete_id.assert_not_awaited()


def test_preserves_existing_and_skips_disabled_or_missing(tmp_path, downloader):
    (tmp_path / "v.1.webp").write_bytes(b"old")
    assert [task[0] for task in queue(downloader, tmp_path)] == ["still"]
    assert not queue(downloader, tmp_path, static="")
    downloader.static_cover = False
    assert not queue(downloader, tmp_path)
    (tmp_path / "v.1.webp").unlink()
    assert queue(downloader, tmp_path)[0][2].name == "v.1.webp"
    downloader.dynamic_cover = False
    assert not queue(downloader, tmp_path)


def test_failure_does_not_clear_video_record(tmp_path, downloader):
    fetch(downloader, tmp_path, "image/jpeg", fail=True)
    downloader.recorder.delete_id.assert_not_awaited()
    assert len(queue(downloader, tmp_path)) == 2


def test_fallback_does_not_clobber_a_title_ending_in_dynamic(tmp_path, downloader):
    existing = tmp_path / "v.1_dynamic.jpeg"
    existing.write_bytes(b"other work")
    fetch(downloader, tmp_path, "image/jpeg")
    assert existing.read_bytes() == b"other work"
    assert (tmp_path / "Covers" / "v.1_dynamic.jpeg").read_bytes() == b"motion"


def test_parallel_duplicate_batches_share_cover_work(tmp_path, downloader):
    async def chunks(_size):
        await asyncio.sleep(0)
        yield b"image"

    response = Mock(status_code=200)
    response.headers = {"Content-Type": "image/jpeg", "Content-Length": "5"}
    response.aiter_content = chunks
    downloader.client.request.return_value = response

    async def run():
        both = [queue(downloader, tmp_path) for _ in range(2)]
        await asyncio.gather(
            *(
                downloader.downloader_chart(
                    tasks,
                    SimpleNamespace(),
                    MagicMock(),
                    semaphore=asyncio.Semaphore(2),
                )
                for tasks in both
            )
        )

    asyncio.run(run())
    assert downloader.client.request.await_count == 2
    assert (tmp_path / "v.1.jpeg").read_bytes() == b"image"
    assert (tmp_path / "Covers" / "v.1_dynamic.jpeg").read_bytes() == b"image"
