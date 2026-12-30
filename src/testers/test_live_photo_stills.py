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


@pytest.fixture
def params(tmp_path, monkeypatch):
    monkeypatch.setattr("src.config.parameter.VOLUME", tmp_path)
    monkeypatch.setattr("src.config.parameter.create_client", Mock())
    monkeypatch.setattr("src.config.parameter.get_ua_sync", Mock(return_value="test"))
    monkeypatch.setattr(
        Parameter, "check_objects_from_external_py", Mock(return_value=(None, None))
    )
    settings = deepcopy(Settings.default)
    settings.update(
        name_format="id", browser_info={}, browser_info_tiktok={}, max_retry=0
    )
    db = AsyncMock()
    db.has_download_data.return_value = False
    recorder = DownloadRecorder(db, True, Mock())
    params = Parameter(
        Mock(), Mock(STATE_KEY="test"), Mock(), Mock(), recorder=recorder, **settings
    )

    async def request(method, url, **kwargs):
        async def data(size):
            if url == "broken":
                raise RequestException("offline")
            yield url.encode()

        kind = "video/mp4" if url.startswith("video") else "image/webp"
        headers = {"Content-Type": kind, "Content-Length": str(len(url))}
        return Mock(headers=headers, aiter_content=data, status_code=200)

    params.client.request = AsyncMock(side_effect=request)
    return params


def slide(video, still="", cover=""):
    addr = dict(data_size=123, height=640, width=480, url_list=[video])
    rate = dict(FPS=30, bit_rate=123, play_addr=addr)
    return dict(
        url_list=[still], video=dict(bit_rate=[rate], cover=dict(url_list=[cover]))
    )


def download(params, images, downloader=None):
    source = dict(aweme_id="42", create_time=1700000000, images=images)
    record = SimpleNamespace(field_keys=["downloads"], save=AsyncMock())
    (item,) = asyncio.run(Extractor(params).run([source], record))
    downloader = downloader or Downloader(params, server_mode=True)
    asyncio.run(downloader.run([item], "detail"))
    return item, params.root / params.folder_name


def test_default_keeps_original_files(params):
    assert params.get_settings_data()["live_photo_cover"] is False
    params.static_cover = True
    item, folder = download(params, [slide("video1", "still1")])
    assert item["downloads"] == ["video1"]
    assert [p.name for p in folder.iterdir()] == ["42_1.mp4"]


def test_existing_downloader_observes_setting_changes(params):
    downloader = Downloader(params, server_mode=True)
    params.recorder.database.has_download_data.return_value = True
    params.set_browser_info = Mock()
    params.set_proxy = AsyncMock()
    for enabled in (True, False):
        model = SettingsModel(live_photo_cover=enabled)
        asyncio.run(params.set_settings_data(model.model_dump()))
        assert params.get_settings_data()["live_photo_cover"] is enabled
        download(
            params,
            [
                slide("video1", "still1" if enabled else "still2"),
                slide("video2", "" if enabled else "other"),
            ],
            downloader,
        )
    params.client.request.assert_awaited_once()
    assert params.client.request.await_args.args[1] == "still1"


def test_mixed_gallery_keeps_numbering_and_skips_missing_stills(params):
    model = SettingsModel(live_photo_cover=True)
    params.set_general_params(model.model_dump(exclude_unset=True))
    assert params.get_settings_data()["live_photo_cover"] is True
    images = [
        slide("video1", "still1", "fallback"),
        {"url_list": ["photo"]},
        slide("video3", cover="still3"),
        slide("video4"),
    ]
    item, folder = download(params, images)
    assert item["downloads"] == ["video1", "photo", "video3", "video4"]
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == {
        "42_1.mp4": b"video1",
        "42_1_still.webp": b"still1",
        "42_2.webp": b"photo",
        "42_3.mp4": b"video3",
        "42_3_still.webp": b"still3",
        "42_4.mp4": b"video4",
    }
    assert params.client.request.await_count == 6
    assert params.recorder.database.write_download_data.await_count == 4


def test_missing_video_address_and_repeated_motion_url(params):
    params.live_photo_cover = True
    _, folder = download(params, [slide("", "still1"), slide("video2", "video2")])
    assert {p.name for p in folder.iterdir()} == {"42_1_still.webp", "42_2.mp4"}
    assert params.client.request.await_count == 2
    params.recorder.database.write_download_data.assert_awaited_once_with("42")


def test_plain_gallery_has_no_extra_downloads(params):
    params.live_photo_cover = True
    item, folder = download(params, [{"url_list": ["photo"]}])
    assert "live_photo_covers" not in item
    assert [p.name for p in folder.iterdir()] == ["42_1.webp"]
    assert params.client.request.await_count == 1


def test_backfill_preserves_record_and_existing_still(params):
    params.live_photo_cover = True
    db = params.recorder.database
    db.has_download_data.return_value = True
    images = [slide("video1", "still1"), slide("video2", "broken")]
    _, folder = download(params, images)
    assert (folder / "42_1_still.webp").read_bytes() == b"still1"
    params.client.request.reset_mock()
    download(params, [slide("video1", "new"), slide("video2", "still2")])
    assert (folder / "42_1_still.webp").read_bytes() == b"still1"
    assert (folder / "42_2_still.webp").read_bytes() == b"still2"
    assert params.client.request.await_count == 1
    db.write_download_data.assert_not_awaited()
    db.delete_download_data.assert_not_awaited()


def test_duplicate_work_only_queues_each_still_once(params):
    params.live_photo_cover = True
    params.recorder.database.has_download_data.return_value = True
    source = dict(
        aweme_id="42",
        create_time=1700000000,
        images=[slide("video1", "still1"), slide("video2", "still2")],
    )
    record = SimpleNamespace(field_keys=["downloads"], save=AsyncMock())
    (item,) = asyncio.run(Extractor(params).run([source], record))
    downloader = Downloader(params, server_mode=True)
    asyncio.run(downloader.run([item, item.copy()], "detail"))
    assert params.client.request.await_count == 2
    folder = params.root / params.folder_name
    assert (folder / "42_1_still.webp").read_bytes() == b"still1"
    assert (folder / "42_2_still.webp").read_bytes() == b"still2"
