import asyncio
from copy import deepcopy
from unittest.mock import Mock

import pytest

from src.config import Parameter, Settings
from src.downloader import Downloader
from src.models.settings import Settings as SettingsModel
from src.module import FFMPEG


def test_existing_settings_use_regular_mp4(tmp_path):
    settings = Settings(tmp_path, Mock())
    settings.path.write_text("{}", encoding="utf-8")
    assert settings.read()["live_output_format"] == "mp4"
    assert (
        SettingsModel(live_output_format="fmp4").model_dump()["live_output_format"]
        == "fmp4"
    )


def record(ffmpeg, url="https://example.invalid/index.m3u8"):
    ffmpeg.run_command = Mock()
    ffmpeg.download(
        [(url, "live clip.mp4")],
        "http://localhost:8080",
        "test agent",
    )
    return ffmpeg.run_command.call_args.args[0]


@pytest.mark.parametrize("value", ["mp4", "other", None, True])
def test_regular_mp4_preserves_command(value):
    ffmpeg = FFMPEG("")
    original = record(ffmpeg)
    assert "-movflags" not in original and "-bsf:a" not in original
    assert original[-3:] == ["-f", "mp4", '"live clip.mp4"']
    ffmpeg.set_live_output_format("fmp4")
    assert "-movflags" in record(ffmpeg)
    ffmpeg.set_live_output_format(value)
    assert record(ffmpeg) == original


@pytest.fixture
def params(tmp_path, monkeypatch):
    monkeypatch.setattr("src.config.parameter.VOLUME", tmp_path)
    monkeypatch.setattr("src.config.parameter.create_client", Mock())
    monkeypatch.setattr("src.config.parameter.get_ua_sync", Mock(return_value="test"))
    monkeypatch.setattr(
        Parameter, "check_objects_from_external_py", Mock(return_value=(None, None))
    )
    config = deepcopy(Settings.default)
    config.update(live_output_format="fmp4", browser_info={}, browser_info_tiktok={})
    return Parameter(
        Mock(), Mock(STATE_KEY="test"), Mock(), Mock(), recorder=Mock(), **config
    )


@pytest.mark.parametrize(
    "url", ["https://example.invalid/index.m3u8", "https://example.invalid/live.flv"]
)
def test_fragmented_mp4_from_settings(params, url):
    assert params.get_settings_data()["live_output_format"] == "fmp4"
    command = record(params.ffmpeg, url)
    assert command[-1] == '"live clip.mp4"'
    assert command[command.index("-movflags") + 1] == "+frag_keyframe+default_base_moof"
    assert "-bsf:a" not in command
    assert command[command.index("-flush_packets") + 1] == "1"
    params.set_general_params({"live_output_format": "mp4"})
    assert command[: command.index("-movflags")] + command[-1:] == record(
        params.ffmpeg, url
    )


def test_setting_applies_to_current_recorder(params):
    downloader = Downloader(params, server_mode=True)
    original = params.ffmpeg
    original.set_live_output_format("mp4")
    original.run_command = Mock()
    params.ffmpeg = FFMPEG("")
    params.ffmpeg.run_command = Mock()
    params.set_general_params({"live_output_format": "fmp4"})
    assert params.get_settings_data()["live_output_format"] == "fmp4"
    assert original.live_output_format == "mp4"
    streams = [
        (
            {"title": "test", "nickname": "user"},
            "",
            "https://example.invalid/stream.flv",
        )
    ]
    asyncio.run(downloader.run_live(streams, tiktok=True))
    original.run_command.assert_not_called()
    assert "-movflags" in params.ffmpeg.run_command.call_args.args[0]
