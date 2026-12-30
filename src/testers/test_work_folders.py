import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.config import Settings
from src.config.parameter import Parameter
from src.downloader import Downloader
from src.manager.cache import Cache
from src.models.settings import Settings as SettingsModel
from src.tools import Cleaner
from src.translation import _


def test_folder_defaults_and_api(tmp_path):
    root = tmp_path / "Volume"
    root.mkdir()
    settings = Settings(root, Mock())
    settings.path.write_text('{"folder_mode": true}', encoding="utf-8")
    migrated = settings.read()
    assert migrated["folder_mode"] is True
    assert not migrated["gallery_folder"]
    assert migrated["folder_name_format"] == ""
    model = SettingsModel(
        folder_name_format="mark id", gallery_folder=True
    ).model_dump()
    assert model["folder_name_format"] == "mark id" and model["gallery_folder"] is True
    params = Parameter.__new__(Parameter)
    params.logger = Mock()
    check = params._Parameter__check_folder_name_format
    assert check(" mark   id ") == ["mark", "id"]
    assert check("wrong") == check("") == []


def setup_download(tmp_path, folder_mode, gallery_folder, keys):
    d = Downloader.__new__(Downloader)
    d.folder_mode = folder_mode
    d.gallery_folder = gallery_folder
    d.name_format = ["id"]
    d.folder_name_format = keys
    d.split = "_"
    d.cache = tmp_path / "Cache"
    d.cache.mkdir()
    d.desc_length, d.name_length = 64, 128
    d.cleaner = Cleaner()
    d.download_image = AsyncMock()
    d.download_video = AsyncMock()
    d.download_music = d.download_cover = d.statistics_count = (
        d.general_progress_object
    ) = Mock()
    d.downloader_chart = AsyncMock()
    return d


@pytest.mark.parametrize(
    "folder_mode,gallery_folder,expected",
    [
        (False, False, [False, False, False]),
        (False, True, [False, True, True]),
        (True, False, [True, True, True]),
        (True, True, [True, True, True]),
    ],
)
def test_folder_modes(tmp_path, folder_mode, gallery_folder, expected):
    d = setup_download(tmp_path, folder_mode, gallery_folder, ["mark", "id"])
    root = tmp_path / "Output"
    root.mkdir()
    data = [
        dict(type=_(kind), id=str(i), mark="作者", desc="简介")
        for i, kind in enumerate(("视频", "图集", "实况"))
    ]
    asyncio.run(d.batch_processing(data, root))
    for i, call in enumerate(
        [d.download_video.call_args, *d.download_image.call_args_list]
    ):
        folder = f"作者_{i}" if expected[i] else ""
        assert call.kwargs["actual_root"] == root / folder / str(i)
        assert call.kwargs["temp_root"] == d.cache / folder / str(i)
        assert call.kwargs["actual_root"].parent.is_dir()


def test_legacy_layout_and_same_name_cache(tmp_path):
    d = setup_download(tmp_path, True, False, [])
    assert d._folder_name({"id": "1"}, "文件") == "文件"
    assert d.deal_folder_path(tmp_path, "文件", True, "文件") == (
        d.cache / "文件",
        tmp_path / "文件" / "文件",
    )
    d.folder_name_format = ["mark"]
    assert d._folder_name({"mark": "..."}, "文件") == "文件"
    assert "/" not in d._folder_name({"mark": "目录/甲"}, "文件")
    first, _ = d.deal_folder_path(tmp_path, "同名", True, "甲")
    second, _ = d.deal_folder_path(tmp_path, "同名", True, "乙")
    assert first != second


@pytest.mark.parametrize(
    "file_name,folder_name,expected",
    [
        (False, True, "新/旧.mp4"),
        (True, False, "旧/新.mp4"),
        (True, True, "新/新.mp4"),
    ],
)
def test_rename_only_fields_in_the_template(tmp_path, file_name, folder_name, expected):
    params = SimpleNamespace(
        logger=Mock(),
        console=Mock(),
        root=tmp_path,
        name_format=["nickname" if file_name else "id"],
        folder_name_format=["nickname" if folder_name else "id"],
        gallery_folder=True,
    )
    db = Mock(
        read_mapping_data=AsyncMock(return_value={"name": "旧", "mark": "备注"}),
        update_mapping_data=AsyncMock(),
    )
    cache = Cache(params, db, False, file_name)
    root = tmp_path / "UID1_备注_发布"
    (root / "旧").mkdir(parents=True)
    (root / "旧" / "旧.mp4").touch()
    (root / "旧.mp4").touch()
    asyncio.run(cache.update_cache(False, "UID", "发布", "1", "新", "备注"))
    assert (root / expected).is_file()
    assert (root / ("新.mp4" if file_name else "旧.mp4")).is_file()


def test_rename_never_overwrites_a_different_existing_file(tmp_path):
    params = SimpleNamespace(
        logger=Mock(),
        console=Mock(),
        root=tmp_path,
        name_format=["nickname"],
        folder_name_format=["id"],
        gallery_folder=True,
    )
    db = Mock(
        read_mapping_data=AsyncMock(return_value={"name": "甲", "mark": "账号"}),
        update_mapping_data=AsyncMock(),
    )
    cache = Cache(params, db, False, True)
    root = tmp_path / "UID1_账号_发布" / "1"
    root.mkdir(parents=True)
    (root / "甲.mp4").write_bytes(b"old")
    (root / "乙.mp4").write_bytes(b"new")
    asyncio.run(cache.update_cache(False, "UID", "发布", "1", "乙", "账号"))
    assert (root / "甲.mp4").read_bytes() == b"old"
    assert (root / "乙.mp4").read_bytes() == b"new"
