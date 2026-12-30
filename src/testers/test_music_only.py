import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from curl_cffi.requests.exceptions import RequestException

from src.config import Parameter, Settings
from src.downloader import Downloader
from src.extract import Extractor
from src.manager import DownloadRecorder
from src.models.settings import Settings as SettingsModel
from src.translation import _


@pytest.fixture
def params(tmp_path, monkeypatch):
    monkeypatch.setattr("src.config.parameter.VOLUME", tmp_path)
    monkeypatch.setattr("src.config.parameter.create_client", Mock())
    monkeypatch.setattr("src.config.parameter.get_ua_sync", Mock(return_value="test"))
    monkeypatch.setattr(
        Parameter, "check_objects_from_external_py", Mock(return_value=(None, None))
    )
    config = deepcopy(Settings.default)
    config.update(
        name_format="id",
        browser_info={},
        browser_info_tiktok={},
        static_cover=True,
        dynamic_cover=True,
        original_quality=True,
        max_retry=0,
    )
    recorder = DownloadRecorder(AsyncMock(), True, Mock())
    recorder.database.has_download_data.return_value = False
    params = Parameter(
        Mock(), Mock(STATE_KEY="test"), Mock(), Mock(), recorder=recorder, **config
    )
    params.set_browser_info = Mock()
    params.set_proxy = AsyncMock()
    return params


def output(kind, broken=False):
    async def request(method, url, **kwargs):
        async def data(size):
            if broken:
                raise RequestException("offline")
            yield url.encode()

        return Mock(
            headers={"Content-Type": kind, "Content-Length": str(len(url))},
            status_code=200,
            aiter_content=data,
        )

    return AsyncMock(side_effect=request)


def work(key="42", kind="视频", url="sound"):
    return dict(
        id=key,
        desc="demo",
        type=_(kind),
        downloads="video" if kind == "视频" else ["photo"],
        music_url=url,
        static_cover="still",
        dynamic_cover="clip",
    )


@pytest.mark.parametrize(
    "mime,ext",
    [
        ("audio/mpeg", "mp3"),
        ("audio/mp4", "m4a"),
        ("video/mp4", "mp4"),
        ("video/quicktime", "mov"),
        ("application/octet-stream", "mp4"),
    ],
)
def test_only_independent_source_with_existing_downloader(params, mime, ext):
    params.client.request = output(mime)
    db = params.recorder.database
    db.has_download_data.return_value = True
    folder = params.root / params.folder_name
    folder.mkdir()
    (folder / "42.mp4").write_bytes(b"original")
    downloader = Downloader(params, server_mode=True)
    assert not params.music
    asyncio.run(params.set_settings_data(SettingsModel(music_only=True).model_dump()))
    assert params.get_settings_data()["music_only"] is True
    for _loop in range(2):
        asyncio.run(downloader.run([work(), work()], "detail"))
    params.client.request.assert_awaited_once()
    assert params.client.request.await_args.args[1] == "sound"
    assert (folder / "Music" / f"42.{ext}").read_bytes() == b"sound"
    assert (folder / "42.mp4").read_bytes() == b"original"
    db.has_download_data.assert_not_awaited()
    db.write_download_data.assert_not_awaited()
    db.delete_download_data.assert_not_awaited()


def test_batch_skips_missing_and_shared_urls_and_disables_covers(params):
    params.music_only = True
    params.client_tiktok.request = output("audio/mp4")
    data = [
        work("1", "图集", "gallery"),
        work("2", "视频", ""),
        work("3", "视频", "video"),
        work("4", "实况", "photo"),
        work("5", "实况", "live"),
    ]
    asyncio.run(
        Downloader(params, server_mode=True).run(
            data, "batch", True, mode="post", user_id="123", user_name="demo"
        )
    )
    assert {call.args[1] for call in params.client_tiktok.request.await_args_list} == {
        "gallery",
        "live",
    }
    assert {p.name for p in params.root.glob("*/Music/*")} == {"1.m4a", "5.m4a"}


def test_failed_music_does_not_change_video_record(params):
    params.client.request = output("audio/mpeg", broken=True)
    params.music_only = True
    asyncio.run(Downloader(params, server_mode=True).run([work()], "detail"))
    params.recorder.database.delete_download_data.assert_not_awaited()
    params.recorder.database.write_download_data.assert_not_awaited()
    assert not list(params.root.glob("Download/Music/*"))


def test_skip_video_probe_and_restore_regular_download(params):
    assert params.get_settings_data()["music_only"] is False
    params.client.get = AsyncMock(side_effect=AssertionError("unexpected video probe"))
    extractor = Extractor(params)
    downloader = Downloader(params, server_mode=True)
    params.set_general_params({"music_only": True})
    record = SimpleNamespace(field_keys=["music_url"], save=AsyncMock())
    source = dict(
        aweme_id="42",
        create_time=1700000000,
        video=dict(play_addr={"uri": "source"}),
        music=dict(play_url={"url_list": ["sound"]}),
    )
    (item,) = asyncio.run(extractor.run([source], record))
    assert item["music_url"] == "sound"
    params.client.get.assert_not_awaited()
    params.set_general_params({"music_only": False})
    downloader.downloader_chart = AsyncMock()
    asyncio.run(downloader.run([work()], "detail"))
    assert [task[0] for task in downloader.downloader_chart.await_args.args[0]] == [
        "video",
        "still",
        "clip",
    ]


def test_concurrent_music_batches_share_one_download(params):
    params.music_only = True
    params.client.request = output("audio/mp4")

    async def run():
        await asyncio.gather(
            *(
                Downloader(params, server_mode=True).run([work()], "detail")
                for _ in range(2)
            )
        )

    asyncio.run(run())
    params.client.request.assert_awaited_once()
    assert (
        params.root / params.folder_name / "Music" / "42.m4a"
    ).read_bytes() == b"sound"


def test_same_name_different_works(params):
    params.music_only = True
    params.name_format = ["desc"]
    params.client.request = output("audio/mpeg")
    downloader = Downloader(params, server_mode=True)
    works = [work("1", url="first"), work("2", url="second"), work("1", url="first")]
    asyncio.run(downloader.run(works, "detail"))
    asyncio.run(downloader.run(works[1:], "detail"))
    folder = params.root / params.folder_name / "Music"
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == {
        "demo_1.mp3": b"first",
        "demo_2.mp3": b"second",
    }
    assert params.client.request.await_count == 2


def test_ensure_untruncated_id_in_music_name(params):
    params.music_only = True
    params.name_format = ["desc", "id"]
    params.name_length = 32
    params.client.request = output("audio/mpeg")
    downloader = Downloader(params, server_mode=True)
    ids = ["1234567890123456789", "2234567890123456789"]
    items = [dict(work(key, url=key), desc="x" * 32) for key in ids]
    asyncio.run(downloader.run(items, "detail"))
    files = list((params.root / params.folder_name / "Music").iterdir())
    assert len(files) == 2
    for path in files:
        assert path.stem.endswith(path.read_text())
        assert len(path.stem) <= params.name_length


@pytest.mark.parametrize(
    "source, status, offset, expected",
    [
        ("changed", 200, 0, b"new"),
        ("same", 206, 3, b"oldnew"),
    ],
)
def test_resume_music_only_for_matching_source(
    params, source, status, offset, expected
):
    params.music_only = True
    downloader = Downloader(params, server_mode=True)
    downloader.WRITE_BUFFER_SIZE = 1

    async def interrupted(size):
        yield b"old"
        raise RequestException("offline")

    async def success(size):
        yield b"new"

    params.client.request = AsyncMock(
        side_effect=[
            Mock(
                status_code=200,
                headers={"Content-Length": "6"},
                aiter_content=interrupted,
                quit_now=asyncio.Event(),
                aclose=AsyncMock(),
            ),
            Mock(
                status_code=status,
                headers={"Content-Length": "3", "Content-Range": "bytes 3-5/6"},
                aiter_content=success,
                quit_now=asyncio.Event(),
                aclose=AsyncMock(),
            ),
        ]
    )
    asyncio.run(downloader.run([work(url="same")], "detail"))
    asyncio.run(downloader.run([work(url=source)], "detail"))
    assert (
        params.client.request.await_args.kwargs["headers"]["Range"]
        == f"bytes={offset}-"
    )
    assert (
        params.root / params.folder_name / "Music" / "42.mp3"
    ).read_bytes() == expected
