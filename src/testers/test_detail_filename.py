from asyncio import run
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from pytest import fixture, mark

from src.downloader import Downloader
from src.tools import Cleaner
from src.translation import _


@fixture
def downloader():
    instance = Downloader.__new__(Downloader)
    instance.cleaner = Cleaner()
    instance.name_format = ["nickname"]
    instance.name_length = 512
    instance.split = "-"
    instance.static_cover = False
    instance.dynamic_cover = False
    return instance


@mark.parametrize(
    "system, text, fits",
    [
        ("Windows", "a" * 251, True),
        ("Windows", "a" * 252, False),
        ("Windows", "汉" * 251, True),
        ("Windows", "𐐀" * 126, False),
        ("Linux", "汉" * 83 + "aa", True),
        ("Linux", "汉" * 84, False),
    ],
    ids=["win-limit", "win-over", "win-han", "win-astral", "utf8-limit", "utf8-over"],
)
def test_video_filename_limits(monkeypatch, downloader, system, text, fits):
    monkeypatch.setattr("platform.system", lambda: system)
    monkeypatch.setattr("src.tools.truncate.fsencode", lambda s: s.encode("utf-8"))
    data = {"nickname": text, "id": "42", "downloads": "video"}
    assert downloader.generate_detail_name(data) == (text if fits else "42")


def test_check_after_cleaning_and_folding(downloader):
    downloader.name_length = 128
    data = {"nickname": "a" * 300, "id": "42"}
    assert downloader.generate_detail_name(data) == "a" * 64 + "..." + "a" * 64
    data["nickname"] = "/" * 300 + "abc"
    assert downloader.generate_detail_name(data) == "abc"
    data["nickname"] = "𐐀" * 200
    assert downloader.generate_detail_name(data) == "42"


def test_url_is_cleaned_before_checking_length(monkeypatch, downloader):
    monkeypatch.setattr("src.tools.cleaner.system", lambda: "Windows")
    downloader.cleaner = Cleaner()
    text = "https://example.invalid/video/?a=1"
    name = downloader.generate_detail_name({"nickname": text, "id": "42"})
    assert "example.invalid" in name
    assert not set(name).intersection('/\\:*?"<>|')


@mark.parametrize(
    "encoding,expected", [("utf-8", "42"), ("gbk", "あ" * 100), ("ascii", "42")]
)
def test_multibyte_name_with_default_length(
    monkeypatch, downloader, encoding, expected
):
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("src.tools.truncate.fsencode", lambda s: s.encode(encoding))
    downloader.name_length = 128
    data = {"nickname": "あ" * 100, "id": "42"}
    assert downloader.generate_detail_name(data) == expected


@mark.parametrize("system", ["Windows", "Linux"])
def test_unencodable_filename_uses_id(monkeypatch, downloader, system):
    monkeypatch.setattr("platform.system", lambda: system)
    monkeypatch.setattr("src.tools.truncate.fsencode", lambda s: s.encode("utf-8"))
    data = {"nickname": "x\ud800y", "id": "42"}
    assert downloader.generate_detail_name(data) == "42"


@mark.parametrize("cover", ["static_cover", "dynamic_cover"])
def test_cover_extension(downloader, cover):
    data = {"id": "42", "nickname": "a" * 251, cover: "cover"}
    assert downloader.generate_detail_name(data) == data["nickname"]
    setattr(downloader, cover, True)
    assert downloader.generate_detail_name(data) == "42"


def test_live_photo_uses_video_extension(downloader):
    item = {
        "id": "42",
        "type": _("实况"),
        "nickname": "a" * 248,
        "downloads": ["image"] * 10,
    }
    assert downloader.generate_detail_name(item) == item["nickname"]
    item["nickname"] += "a"
    assert downloader.generate_detail_name(item) == "42"


@fixture
def batch(downloader, tmp_path):
    downloader.desc_length = 64
    downloader.folder_mode = True
    downloader.folder_name_format = []
    downloader.gallery_folder = False
    downloader.cache = tmp_path / "cache"
    downloader.music = False
    downloader.recorder = SimpleNamespace(has_id=AsyncMock(return_value=False))
    downloader.downloader_chart = AsyncMock()
    downloader.general_progress_object = Mock()
    downloader.statistics_count = Mock()

    def queue(*items):
        defaults = dict(desc="", static_cover="", dynamic_cover="", music_url="")
        run(downloader.batch_processing([defaults | item for item in items], tmp_path))
        return downloader.downloader_chart.call_args.args[0]

    return queue


def test_gallery_uses_longest_index_for_all_paths(downloader, tmp_path, batch):
    item = {
        "id": "42",
        "type": _("图集"),
        "nickname": "a" * 248,
        "downloads": ["image"] * 10,
    }
    tasks = batch(item)
    assert len(tasks) == 10
    for index, task in enumerate(tasks, 1):
        cache, target = task[1:3]
        assert cache == downloader.cache / f"42_{index}.jpeg"
        assert target == tmp_path / "42" / f"42_{index}.jpeg"


@mark.parametrize("reverse", [False, True])
@mark.parametrize("folder", [False, True])
def test_fallback_preserves_configured_names(batch, downloader, reverse, folder):
    downloader.folder_mode = folder
    items = [
        dict(id=id_, nickname=name, type=_("视频"), downloads="video")
        for id_, name in [("42", "a" * 252), ("43", "42"), ("44", "42-1")]
    ]
    tasks = batch(*(items[::-1] if reverse else items))
    assert len(tasks) == 3
    expected = {"42": "42-2.mp4", "43": "42.mp4", "44": "42-1.mp4"}
    for column in (1, 2):
        assert {t[4]: t[column].name for t in tasks} == expected


def test_fallback_avoids_indexed_name_conflict(batch, downloader):
    downloader.folder_mode = False
    tasks = batch(
        dict(id="42", nickname="a" * 252, type=_("实况"), downloads=["video"]),
        dict(id="43", nickname="42_1", type=_("视频"), downloads="video"),
    )
    for column in (1, 2):
        assert [t[column].name for t in tasks] == ["42-1_1.mp4", "42_1.mp4"]
