from copy import deepcopy
from unittest.mock import Mock

import pytest

from src.config import Parameter, Settings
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


def record(ffmpeg):
    ffmpeg.run_command = Mock()
    ffmpeg.download(
        [("https://example.invalid/index.m3u8", "live clip.mp4")],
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
    ffmpeg.set_live_output_format(value)
    assert record(ffmpeg) == original


def test_fragmented_mp4_from_settings(tmp_path, monkeypatch):
    monkeypatch.setattr("src.config.parameter.VOLUME", tmp_path)
    monkeypatch.setattr("src.config.parameter.create_client", Mock())
    monkeypatch.setattr("src.config.parameter.get_ua_sync", Mock(return_value="test"))
    monkeypatch.setattr(
        Parameter, "check_objects_from_external_py", Mock(return_value=(None, None))
    )
    config = deepcopy(Settings.default)
    config.update(live_output_format="fmp4", browser_info={}, browser_info_tiktok={})
    params = Parameter(
        Mock(), Mock(STATE_KEY="test"), Mock(), Mock(), recorder=Mock(), **config
    )
    assert params.get_settings_data()["live_output_format"] == "fmp4"
    command = record(params.ffmpeg)
    assert command[-1] == '"live clip.mp4"'
    assert (
        command[command.index("-movflags") + 1]
        == "+frag_keyframe+delay_moov+default_base_moof"
    )
    assert command[command.index("-bsf:a") + 1] == "aac_adtstoasc"
    assert command[command.index("-flush_packets") + 1] == "1"
    params.set_general_params({"live_output_format": "mp4"})
    assert command[: command.index("-bsf:a")] + command[-1:] == record(params.ffmpeg)
