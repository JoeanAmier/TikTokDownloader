import asyncio
import errno
import os
import shutil
import sys
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from aiofiles.threadpool.binary import AsyncFileIO

from src.config import Parameter, Settings
from src.downloader import Downloader
from src.models.settings import Settings as SettingsModel
from src.translation import _


def response(*parts, offset=None, unknown=False):
    async def chunks(_size):
        for part in parts:
            yield part

    length = sum(map(len, parts))
    headers = {"Content-Type": "video/mp4"}
    if not unknown:
        headers["Content-Length"] = str(length)
    if offset is not None:
        headers["Content-Range"] = (
            f"bytes {offset}-{offset + length - 1}/{offset + length}"
        )
    return Mock(
        status_code=206 if offset is not None else 200,
        headers=headers,
        aiter_content=chunks,
        quit_now=asyncio.Event(),
        aclose=AsyncMock(),
    )


@pytest.fixture
def context(tmp_path, monkeypatch):
    monkeypatch.setattr("src.config.parameter.VOLUME", tmp_path)
    monkeypatch.setattr("src.config.parameter.create_client", Mock())
    monkeypatch.setattr("src.config.parameter.get_ua_sync", Mock(return_value="test"))
    monkeypatch.setattr(
        Parameter, "check_objects_from_external_py", Mock(return_value=(None, None))
    )
    monkeypatch.setattr("src.tools.retry.wait", AsyncMock())
    monkeypatch.setattr(sys, "stdin", Mock(isatty=Mock(return_value=True)))
    config = deepcopy(Settings.default)
    config.update(browser_info={}, browser_info_tiktok={}, max_retry=2)
    params = Parameter(
        Mock(), Mock(STATE_KEY="test"), Mock(), Mock(), recorder=AsyncMock(), **config
    )
    params.client.request = AsyncMock(return_value=response(b"abc"))
    params.console.input.return_value = "skip"
    d = Downloader(params, server_mode=True)
    d.WRITE_BUFFER_SIZE = 2
    return SimpleNamespace(
        d=d,
        params=params,
        cache=params.cache / "clip",
        actual=tmp_path / "clip.mp4",
        count=SimpleNamespace(downloaded_video=set()),
        progress=MagicMock(),
        files=[],
    )


def task(c, name="clip", kind="视频"):
    return (
        f"https://example.invalid/{name}",
        c.cache.with_name(name),
        c.actual.with_name(name + ".mp4"),
        f"【{_(kind)}】{name}",
        "123",
        "mp4",
    )


def download(c, **kwargs):
    return asyncio.run(
        c.d.request_file(
            *task(c),
            count=c.count,
            progress=c.progress,
            transcription_files=c.files,
            **kwargs,
        )
    )


def test_default_migration_and_settings_roundtrip(context, tmp_path):
    settings = Settings(tmp_path, Mock())
    settings.path.write_text('{"download": true}', encoding=settings.encode)
    assert settings.read()["min_free_space"] == 0
    for requested, expected in [(8, 8), (-1, 0)]:
        values = SettingsModel(min_free_space=requested).model_dump(exclude_unset=True)
        context.params.set_general_params(values)
        assert context.params.get_settings_data()["min_free_space"] == expected


@pytest.mark.parametrize(
    "server, tty, terminal",
    [
        (True, True, True),
        (False, False, True),
        (False, True, False),
        (False, True, True),
    ],
)
def test_preserves_partial_without_network_retry(
    context, monkeypatch, server, tty, terminal
):
    c = context
    c.d = Downloader(c.params, server_mode=server)
    sys.stdin.isatty.return_value = tty
    c.params.console.is_terminal = terminal
    c.cache.write_bytes(b"old")
    reply = response(b"abc", offset=3)
    c.d.client.request.return_value = reply
    c.params.set_general_params({"min_free_space": 1})
    monkeypatch.setattr(
        shutil, "disk_usage", lambda _: SimpleNamespace(free=1024**2 + 2)
    )
    assert download(c) is False
    assert c.cache.read_bytes() == b"old" and not c.actual.exists()
    assert reply.quit_now.is_set()
    reply.aclose.assert_awaited_once()
    c.d.client.request.assert_awaited_once()
    c.params.recorder.update_id.assert_not_awaited()
    assert not c.files and not c.count.downloaded_video
    c.progress.remove_task.assert_called_once()
    assert c.params.console.input.call_count == int(tty and terminal and not server)


def test_cleanup_and_resume_even_without_network_retries(context, monkeypatch):
    c = context
    c.d = Downloader(c.params)
    c.d.max_retry = 0
    c.cache.write_bytes(b"a")
    first = response(b"bc", offset=1)
    c.d.client.request.side_effect = [first, response(b"bc", offset=1)]
    capacity = SimpleNamespace(free=0)
    monkeypatch.setattr(shutil, "disk_usage", lambda _: capacity)

    def cleanup(_):
        assert first.quit_now.is_set()
        assert c.cache.read_bytes() == b"a"
        capacity.free = 2
        return ""

    c.params.console.input.side_effect = cleanup
    assert download(c)
    assert c.actual.read_bytes() == b"abc"
    assert c.params.console.input.call_count == 1
    assert c.d.client.request.await_count == 2


def test_resume_only_requires_remaining_bytes(context, monkeypatch):
    c = context
    c.cache.write_bytes(b"ab")
    c.d.client.request.return_value = response(b"cde", offset=2)
    c.params.set_general_params({"min_free_space": 1})
    monkeypatch.setattr(
        shutil, "disk_usage", lambda _: SimpleNamespace(free=1024**2 + 3)
    )
    assert download(c)
    assert c.d.client.request.await_args.kwargs["headers"]["Range"] == "bytes=2-"
    assert c.actual.read_bytes() == b"abcde"


def test_full_response_overwrites_old_partial(context):
    c = context
    c.d.max_size = 3
    c.cache.write_bytes(b"old")
    assert download(c)
    assert c.actual.read_bytes() == b"abc"
    assert c.progress.add_task.call_args.kwargs["completed"] == 0


def test_mismatched_range_never_appends(context):
    c = context
    c.cache.write_bytes(b"ab")
    c.d.client.request.return_value = response(b"c", offset=1)
    assert not download(c)
    assert c.cache.read_bytes() == b"ab" and not c.actual.exists()


def test_unknown_length_stops_before_next_write(context, monkeypatch):
    c = context
    c.d.client.request.return_value = response(b"ab", b"cd", unknown=True)
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda _: SimpleNamespace(
            free=3 - (c.cache.stat().st_size if c.cache.exists() else 0)
        ),
    )
    assert not download(c, unknown_size=True)
    assert c.cache.read_bytes() == b"ab" and not c.actual.exists()
    c.params.recorder.update_id.assert_not_awaited()
    c.d.client.request.assert_awaited_once()


def test_disk_full_then_continue_uses_actual_written_offset(context, monkeypatch):
    c = context
    c.d = Downloader(c.params)
    c.params.console.input.side_effect = ["", "skip"]
    c.d.client.request.side_effect = [response(b"abc"), response(b"bc", offset=1)]
    write = AsyncFileIO.write

    async def interrupted(stream, data):
        if bytes(data) == b"abc":
            await write(stream, data[:1])
            raise OSError(errno.ENOSPC, "full")
        return await write(stream, data[:1])

    monkeypatch.setattr(AsyncFileIO, "write", interrupted)
    assert download(c)
    c.params.console.input.assert_called_once()
    calls = c.d.client.request.await_args_list
    assert [call.kwargs["headers"]["Range"] for call in calls] == [
        "bytes=0-",
        "bytes=1-",
    ]
    assert c.actual.read_bytes() == b"abc" and not c.cache.exists()
    c.params.recorder.update_id.assert_awaited_once_with("123")
    assert c.files == [c.actual]


def test_windows_disk_full_skips_without_restarting(context, monkeypatch):
    c = context
    error = OSError("disk full")
    error.winerror = 112
    monkeypatch.setattr(AsyncFileIO, "write", AsyncMock(side_effect=error))
    assert download(c) is False
    c.d.client.request.assert_awaited_once()
    c.params.console.input.assert_not_called()
    c.params.recorder.update_id.assert_not_awaited()
    assert not c.actual.exists()


def test_target_disk_preflight_requires_full_size(context, monkeypatch):
    c = context
    monkeypatch.setattr("src.downloader.storage.same_disk", lambda *_: False)
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda path: SimpleNamespace(free=3 if path == c.cache.parent else 4),
    )
    c.cache.write_bytes(b"ab")
    c.d.client.request.return_value = response(b"cde", offset=2)
    assert not download(c)
    assert c.cache.read_bytes() == b"ab" and not c.actual.exists()
    c.d.client.request.assert_awaited_once()


@pytest.mark.parametrize("retry", [True, False])
def test_cross_disk_interruption_never_publishes_partial(context, monkeypatch, retry):
    c = context
    c.d = Downloader(c.params, server_mode=not retry)
    c.params.console.input.side_effect = ["", "skip"]
    monkeypatch.setattr("src.downloader.storage.same_disk", lambda *_: False)
    c.actual.write_bytes(b"original")
    before = set(c.actual.parent.iterdir())
    write = c.d.storage.write
    failed = False

    async def interrupted(stream, path, data):
        nonlocal failed
        if path == c.actual and not failed:
            failed = True
            await write(stream, path, data[:1])
            raise OSError(errno.ENOSPC, "full")
        await write(stream, path, data)

    monkeypatch.setattr(c.d.storage, "write", interrupted)
    assert download(c) is retry
    assert failed and set(c.actual.parent.iterdir()) == before
    c.d.client.request.assert_awaited_once()
    if retry:
        assert c.actual.read_bytes() == b"abc" and not c.cache.exists()
        c.params.console.input.assert_called_once()
    else:
        assert c.actual.read_bytes() == b"original" and c.cache.read_bytes() == b"abc"
        c.params.recorder.update_id.assert_not_awaited()


def test_parallel_writers_recheck_space_and_leave_work_unrecorded(context, monkeypatch):
    c = context
    c.d.client.request.side_effect = [response(b"ab"), response(b"cd")]
    items = [task(c, name, "实况") for name in ("first", "second")]
    c.count.downloaded_live = set()

    def disk_usage(_):
        used = sum(p.stat().st_size for item in items for p in item[1:3] if p.is_file())
        return SimpleNamespace(free=3 - used)

    monkeypatch.setattr(shutil, "disk_usage", disk_usage)
    asyncio.run(
        c.d.downloader_chart(items, c.count, c.progress, semaphore=asyncio.Semaphore(2))
    )
    assert sum(item[2].is_file() for item in items) == 1
    assert not c.count.downloaded_live
    c.params.recorder.update_id.assert_not_awaited()
    assert c.d.client.request.await_count == 2


@pytest.mark.parametrize("same_cache", [False, True])
def test_overlapping_requests_are_serialized_by_path(context, same_cache):
    c = context
    started = asyncio.Event()
    release = asyncio.Event()
    active = maximum = 0

    async def request(*args, **kwargs):
        nonlocal active, maximum
        active += 1
        maximum = max(active, maximum)
        started.set()

        async def chunks(_size):
            nonlocal active
            await release.wait()
            active -= 1
            yield b"abc"

        reply = response(b"abc")
        reply.aiter_content = chunks
        return reply

    c.d.client.request.side_effect = request
    shared = task(c)
    other = list(shared)
    other[2 if same_cache else 1] = (
        c.actual.with_name("other.mp4") if same_cache else c.cache.with_name("other")
    )

    async def run():
        def start(d, item):
            return asyncio.create_task(
                d.request_file(*item, count=c.count, progress=c.progress)
            )

        first = start(c.d, shared)
        await asyncio.wait_for(started.wait(), 2)
        second = start(Downloader(c.params, server_mode=True), other)
        await asyncio.sleep(0)
        release.set()
        return await asyncio.gather(first, second)

    assert all(asyncio.run(run()))
    assert maximum == 1
    assert c.actual.read_bytes() == other[2].read_bytes() == b"abc"


@pytest.mark.parametrize(
    "span", [None, "", "bytes 2-3/8", "bytes 2-4/5", "bytes 2-1/4"]
)
def test_rejects_invalid_partial_response_headers(context, span):
    c = context
    c.d.max_retry = 0
    c.cache.write_bytes(b"ab")
    reply = response(b"cd", offset=2)
    if span is None:
        del reply.headers["Content-Range"]
    else:
        reply.headers["Content-Range"] = span
    c.d.client.request.return_value = reply
    assert not download(c)
    assert c.cache.read_bytes() == b"ab" and not c.actual.exists()
    c.params.recorder.update_id.assert_not_awaited()
    assert reply.quit_now.is_set()


@pytest.mark.parametrize("payload", [b"", b"c", b"cdef"])
def test_partial_response_must_deliver_exact_range(context, payload):
    c = context
    c.d.max_retry = 0
    c.cache.write_bytes(b"ab")
    reply = response(payload, offset=2)
    reply.headers.update({"Content-Range": "bytes 2-4/5", "Content-Length": "3"})
    c.d.client.request.return_value = reply
    assert not download(c)
    assert not c.actual.exists() and not c.files
    c.params.recorder.update_id.assert_not_awaited()


def test_empty_unknown_size_is_not_success(context):
    c = context
    c.d.max_retry = 0
    c.d.client.request.return_value = response(unknown=True)
    assert not download(c, unknown_size=True)
    assert not c.actual.exists()
    c.params.recorder.update_id.assert_not_awaited()


def test_cancelled_batch_records_only_complete_works(context):
    c = context
    c.count.downloaded_live = set()
    first = task(c)
    group = [list(task(c, name, "实况")) for name in ("one", "two")]
    for item in group:
        item[4] = "incomplete"
    waiting = asyncio.Event()

    async def request(method, url, **kwargs):
        if url.endswith("two"):
            waiting.set()
            await asyncio.Event().wait()
        return response(b"abc")

    c.d.client.request.side_effect = request

    async def run():
        batch = asyncio.create_task(
            c.d.downloader_chart(
                [first, *group], c.count, c.progress, semaphore=asyncio.Semaphore(3)
            )
        )
        await waiting.wait()
        while not (first[2].exists() and group[0][2].exists()):
            await asyncio.sleep(0.001)
        batch.cancel()
        with pytest.raises(asyncio.CancelledError):
            await batch

    asyncio.run(asyncio.wait_for(run(), 3))
    c.d.recorder.update_id.assert_awaited_once_with("123")
    assert c.count.downloaded_video == {"123"} and not c.count.downloaded_live


def unsatisfied(size):
    reply = response()
    reply.status_code = 416
    reply.headers = {"Content-Range": f"bytes */{size}"}
    return reply


@pytest.mark.parametrize("payload", [b"", b"abc"])
def test_416_and_length_alone_are_not_a_completion_marker(context, payload):
    c = context
    c.cache.write_bytes(payload)
    c.d.client.request.return_value = unsatisfied(len(payload))
    assert not download(c)
    assert c.cache.read_bytes() == payload and not c.actual.exists()
    c.d.client.request.assert_awaited_once()
    c.d.recorder.update_id.assert_not_awaited()


@pytest.mark.parametrize("changed", [None, "source", "file", "size"])
def test_recover_verified_cache_after_skipping_final_copy(
    context, monkeypatch, changed
):
    c = context
    c.d = Downloader(c.params)
    monkeypatch.setattr("src.downloader.storage.same_disk", lambda *_: False)
    reply = response(b"abc")
    reply.headers["Content-Type"] = "video/quicktime"
    c.d.client.request.return_value = reply

    def usage(path):
        full = (
            path == c.actual.parent and c.cache.exists() and c.cache.stat().st_size == 3
        )
        return SimpleNamespace(free=0 if full else 100)

    monkeypatch.setattr(shutil, "disk_usage", usage)
    assert download(c) is False
    c.params.console.input.assert_called_once()
    c.d.client.request.assert_awaited_once()
    assert c.cache.read_bytes() == b"abc"
    target = c.actual.with_suffix(".mov")
    assert not target.exists()
    c.d = Downloader(c.params, server_mode=True)
    c.d.client.request.return_value = unsatisfied(4 if changed == "size" else 3)
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=100))
    item = list(task(c))
    if changed == "source":
        item[0] += "?other"
    elif changed == "file":
        c.cache.write_bytes(b"xyz")
        os.utime(c.cache, (1_600_000_000, 1_600_000_000))
    result = asyncio.run(
        c.d.request_file(
            *item, count=c.count, progress=c.progress, transcription_files=c.files
        )
    )
    assert c.d.client.request.await_count == 2
    if changed:
        assert not result and c.cache.is_file() and not target.exists()
        c.d.recorder.update_id.assert_not_awaited()
    else:
        assert result and target.read_bytes() == b"abc" and not c.cache.exists()
        assert c.files == [target]
        c.d.recorder.update_id.assert_awaited_once_with("123")


def test_explicit_skip_on_save_does_not_retry_get(context, monkeypatch):
    c = context
    c.d = Downloader(c.params)
    c.params.console.input.return_value = "skip"
    monkeypatch.setattr(
        c.d.storage, "_move", AsyncMock(side_effect=OSError(errno.ENOSPC, "full"))
    )
    assert download(c) is False
    assert c.cache.read_bytes() == b"abc" and not c.actual.exists()
    c.params.console.input.assert_called_once()
    c.d.client.request.assert_awaited_once()
    c.d.recorder.update_id.assert_not_awaited()


def test_filesystem_quota_is_not_a_network_retry(context, monkeypatch):
    c = context
    monkeypatch.setattr(errno, "EDQUOT", getattr(errno, "EDQUOT", 122), raising=False)
    write = AsyncFileIO.write

    async def fail_quota(stream, data):
        await write(stream, data[:1])
        raise OSError(errno.EDQUOT, "quota exhausted")

    monkeypatch.setattr(AsyncFileIO, "write", fail_quota)
    assert not download(c)
    assert c.cache.read_bytes() == b"a" and not c.actual.exists()
    c.d.client.request.assert_awaited_once()
    c.d.recorder.update_id.assert_not_awaited()
