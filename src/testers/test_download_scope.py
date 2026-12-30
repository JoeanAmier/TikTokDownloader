import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.config import Parameter, Settings
from src.downloader import Downloader
from src.extract import Extractor
from src.models.settings import Settings as SettingsModel
from src.translation import _
from src.translation.translate import translation_manager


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
        folder_mode=True,
        music=True,
        static_cover=True,
    )
    recorder = SimpleNamespace(has_id=AsyncMock(return_value=False))
    return Parameter(
        Mock(), Mock(STATE_KEY="test"), Mock(), Mock(), recorder=recorder, **config
    )


def works():
    return [
        dict(
            id=id_,
            type=_(kind),
            desc="demo",
            downloads=id_ if kind == "视频" else [id_],
            music_url=id_ + "_music",
            static_cover=id_ + "_cover",
            dynamic_cover="",
        )
        for id_, kind in [("1", "视频"), ("2", "图集"), ("3", "实况")]
    ]


@pytest.mark.parametrize("mode,tiktok", [("detail", True), ("batch", False)])
@pytest.mark.parametrize(
    "scope,ids", [("video", "1"), ("gallery", "2"), ("live_photo", "3"), ("all", "123")]
)
def test_filter_before_creating_folders_and_enqueuing_extras(
    params, mode, tiktok, scope, ids
):
    downloader = Downloader(params, server_mode=True)
    params.set_browser_info = Mock()
    params.set_proxy = AsyncMock()
    asyncio.run(
        params.set_settings_data(SettingsModel(download_scope=scope).model_dump())
    )
    downloader.downloader_chart = AsyncMock()
    source = works()
    asyncio.run(
        downloader.run(
            source, mode, tiktok, mode="post", user_id="123", user_name="user"
        )
    )
    assert [item["id"] for item in source] == ["1", "2", "3"]
    tasks = downloader.downloader_chart.await_args.args[0]
    assert [task[0] for task in tasks] == [
        id_ + suffix for id_ in ids for suffix in ("", "_music", "_cover")
    ]
    assert {f.name for f in params.root.glob("*/*") if f.is_dir()} == set(ids)
    assert {call.args[0] for call in params.recorder.has_id.await_args_list} == set(ids)
    assert params.get_settings_data()["download_scope"] == scope


def test_empty_selection_and_other_modes(params):
    params.download_scope = "gallery"
    downloader = Downloader(params, server_mode=True)
    downloader.run_general = AsyncMock()
    downloader.run_live = AsyncMock()
    downloader.run_music = AsyncMock()
    asyncio.run(downloader.run(works()[:1], "detail"))
    downloader.run_general.assert_not_awaited()
    asyncio.run(downloader.run([("title", "stream")], "live"))
    downloader.run_live.assert_awaited_once()
    asyncio.run(downloader.run([{"id": "1"}], "music"))
    downloader.run_music.assert_awaited_once()
    downloader.download = False
    asyncio.run(downloader.run(works(), "detail"))
    downloader.run_general.assert_not_awaited()


def test_settings_and_excluded_video_metadata(params):
    assert params.get_settings_data()["download_scope"] == "all"
    params.set_general_params({"download_scope": "video"})
    assert params.download_scope == "video"
    params.set_general_params({"download_scope": ["invalid"]})
    assert params.download_scope == "all"
    params.original_quality = True
    extractor = Extractor(params)
    params.set_general_params({"download_scope": "gallery"})
    params.client.get = AsyncMock(
        side_effect=AssertionError("unexpected media request")
    )
    record = SimpleNamespace(field_keys=["id", "type"], save=AsyncMock())
    source = dict(
        aweme_id="42", create_time=1700000000, video=dict(play_addr={"uri": "video"})
    )
    (item,) = asyncio.run(extractor.run([source], record))
    assert item["id"] == "42"
    record.save.assert_awaited_once_with(["42", _("视频")])
    params.client.get.assert_not_awaited()


@pytest.mark.parametrize(
    "scope,expected",
    [
        ("video", ["video"]),
        ("gallery", ["photo"]),
        ("live_photo", ["live"]),
        ("all", ["video", "photo", "live"]),
    ],
)
def test_switch_language_between_extraction_and_download(
    params, monkeypatch, scope, expected
):
    monkeypatch.setattr(
        translation_manager,
        "current_translator",
        translation_manager.setup_translation("zh_CN"),
    )

    def video(url):
        address = dict(data_size=50, height=640, width=480, url_list=[url])
        return dict(bit_rate=[dict(FPS=30, bit_rate=500, play_addr=address)])

    source = [
        dict(aweme_id="1", video=video("video")),
        dict(aweme_id="2", images=[dict(url_list=["photo"])]),
        dict(aweme_id="3", images=[dict(video=video("live"))]),
    ]
    record = SimpleNamespace(field_keys=["id", "type"], save=AsyncMock())
    data = asyncio.run(Extractor(params).run(source, record))
    params.download_scope = scope
    downloader = Downloader(params, server_mode=True)
    downloader.downloader_chart = AsyncMock()
    translation_manager.switch_language("en_US")
    asyncio.run(downloader.run(data, "detail"))
    tasks = downloader.downloader_chart.await_args.args[0]
    assert [task[0] for task in tasks] == expected
    assert [row["type"] for row in data] == ["视频", "图集", "实况"]
    labels = {"video": _("视频"), "photo": _("图集"), "live": _("实况")}
    for task in tasks:
        assert task[3].startswith(f"【{labels[task[0]]}】")


def test_older_pending_settings_cannot_revert_newer_scope(params):
    params.set_browser_info = Mock()
    params.set_cookie = Mock()
    params.set_urls_params = Mock()

    async def apply():
        entered, release = asyncio.Event(), asyncio.Event()

        async def wait_first(*_):
            if not entered.is_set():
                entered.set()
                await release.wait()

        params.set_proxy = wait_first
        older = asyncio.create_task(
            params.set_settings_data(SettingsModel(download_scope="video").model_dump())
        )
        await entered.wait()
        try:
            await params.set_settings_data(
                SettingsModel(download_scope="gallery").model_dump()
            )
        finally:
            release.set()
            await older
        await params.set_settings_data(SettingsModel().model_dump())
        assert params.download_scope == "gallery"

    asyncio.run(apply())


def test_failed_settings_keep_previous_scope(params, tmp_path):
    params.set_browser_info = Mock()
    params.set_cookie = Mock()
    params.set_urls_params = Mock()
    params.set_proxy = AsyncMock(side_effect=RuntimeError)
    settings = SettingsModel(download_scope="gallery")
    with pytest.raises(RuntimeError):
        asyncio.run(params.set_settings_data(settings.model_dump()))
    assert params.download_scope == "all"

    params.set_proxy = AsyncMock()
    path = tmp_path / "existing-file"
    path.touch()
    settings.root = str(path)
    with pytest.raises(FileExistsError):
        asyncio.run(params.set_settings_data(settings.model_dump()))
    assert params.download_scope == "all"
