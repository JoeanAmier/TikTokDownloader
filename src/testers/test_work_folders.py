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
    assert migrated["gallery_folder"] is False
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
        temp = call.kwargs["temp_root"]
        assert temp.name == str(i)
        assert temp.parent.is_dir() and (temp.parent != d.cache) == bool(folder)
        assert call.kwargs["actual_root"].parent.is_dir() == (not folder or folder_mode)


def test_legacy_layout_and_same_name_cache(tmp_path):
    d = setup_download(tmp_path, True, False, [])
    assert d._folder_name({"id": "1"}, "文件") == "文件"
    assert d.deal_folder_path(tmp_path, "文件", True, "文件") == (
        d.cache / "文件",
        tmp_path / "文件" / "文件",
    )
    d.folder_name_format = ["mark"]
    assert d._folder_name({"mark": "..."}, "文件") == "文件"
    assert d._folder_name({"mark": "目录/甲"}, "文件") == "目录甲"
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


def test_cache_for_same_gallery_name_in_different_accounts(tmp_path):
    d = setup_download(tmp_path, False, True, [])
    a, b = tmp_path / "one", tmp_path / "two"
    a.mkdir()
    b.mkdir()
    first, _ = d.deal_folder_path(a, "同名", True, "同名")
    again, _ = d.deal_folder_path(a, "同名", True, "同名")
    second, _ = d.deal_folder_path(b, "同名", True, "同名")
    flat, _ = d.deal_folder_path(a, "同名")
    assert first == again
    assert len({first, second, flat}) == 3


def test_live_settings_refresh(tmp_path):
    d = setup_download(tmp_path, False, False, [])
    params = Parameter.__new__(Parameter)
    params.logger = params.console = Mock()
    params.split, params.name_length, params.desc_length = "_", 128, 64
    params.folder_mode, params.gallery_folder = False, False
    params.name_format, params.folder_name_format = ["id"], []
    params.root = tmp_path
    params._Parameter__CHECK = {
        "folder_name_format": params._Parameter__check_folder_name_format,
        "gallery_folder": params.check_bool_false,
    }
    c = Cache(params, Mock(), False, False)
    params.set_general_params(
        {"folder_name_format": "nickname id", "gallery_folder": True}
    )
    d.configure_folders(params)
    c.configure_folders(params)
    assert d.gallery_folder is c.gallery_folder is True
    assert c.folder_keys == ["nickname", "id"]
    assert d._folder_name({"nickname": "甲", "id": "1"}, "x") == "甲_1"


@pytest.mark.parametrize("error", [PermissionError, OSError, None])
def test_custom_folder_rename_by_field(tmp_path, monkeypatch, error):
    d = setup_download(tmp_path, False, True, ["desc", "nickname"])
    d.name_length = 32
    old = {"name": "旧/昵称很长很长很长很长很长", "mark": "账号"}
    name = "新/作者名称很长很长很长很长"
    params = SimpleNamespace(
        root=tmp_path,
        logger=Mock(),
        console=Mock(),
        name_format=["id"],
        folder_name_format=d.folder_name_format,
        gallery_folder=True,
    )
    item = dict(id="7", type=_("图集"), desc="旧昵称开头", nickname=name, mark="账号")
    changes = d.folder_renames([item], old, "账号", name)
    before = d._folder_name(dict(item, nickname=old["name"]), "7")
    after = d._folder_name(item, "7")
    assert changes == {before: after} and after.startswith("旧昵称开头")
    assert "/" not in after and "..." in after
    root = tmp_path / "UID1_账号_发布"
    (root / before).mkdir(parents=True)
    (root / before / "7.mp4").write_bytes(b"data")
    db = Mock(
        read_mapping_data=AsyncMock(return_value=old), update_mapping_data=AsyncMock()
    )
    c = Cache(params, db, False, False)
    if error:
        with monkeypatch.context() as ctx:
            ctx.setattr(type(root), "rename", Mock(side_effect=error))
            c.console.input.return_value = "skip"
            asyncio.run(
                c.update_cache(False, "UID", "发布", "1", name, "账号", changes)
            )
        db.update_mapping_data.assert_not_awaited()
        assert (root / before / "7.mp4").read_bytes() == b"data"
    asyncio.run(c.update_cache(False, "UID", "发布", "1", name, "账号", changes))
    assert (root / after / "7.mp4").read_bytes() == b"data"
    db.update_mapping_data.assert_awaited_once_with("1", name, "账号")


@pytest.fixture
def folder_cache(tmp_path):
    params = SimpleNamespace(
        root=tmp_path,
        logger=Mock(),
        console=Mock(),
        name_format=["id"],
        folder_name_format=["nickname", "id"],
        gallery_folder=True,
    )
    db = Mock(
        read_mapping_data=AsyncMock(return_value={"name": "Alice", "mark": "A"}),
        update_mapping_data=AsyncMock(),
    )
    return Cache(params, db, False, False)


def test_partial_rename_keeps_old_mapping_until_retry(tmp_path, folder_cache):
    root = tmp_path / "UID1_A_发布"
    changes = {"Alice_1": "Bob_1", "Alice_2": "Bob_2"}
    for folder in ("Alice_1", "Alice_2", "Bob_2"):
        (root / folder).mkdir(parents=True)
        (root / folder / "data").write_text(folder)

    def update():
        asyncio.run(
            folder_cache.update_cache(False, "UID", "发布", "1", "Bob", "B", changes)
        )

    update()
    folder_cache.database.update_mapping_data.assert_not_awaited()
    assert (root / "Bob_1" / "data").read_text() == "Alice_1"
    assert (root / "Alice_2" / "data").read_text() == "Alice_2"
    assert (root / "Bob_2" / "data").read_text() == "Bob_2"

    (root / "Bob_2").rename(tmp_path / "kept")
    update()
    new_root = tmp_path / "UID1_B_发布"
    assert (new_root / "Bob_1" / "data").read_text() == "Alice_1"
    assert (new_root / "Bob_2" / "data").read_text() == "Alice_2"
    assert (tmp_path / "kept" / "data").read_text() == "Bob_2"
    folder_cache.database.update_mapping_data.assert_awaited_once_with("1", "Bob", "B")


def test_case_only_rename_accepts_the_same_directory(tmp_path, folder_cache):
    root = tmp_path / "UID1_A_发布"
    (root / "Alice_1").mkdir(parents=True)
    (root / "Alice_1" / "data").touch()
    asyncio.run(
        folder_cache.update_cache(
            False, "UID", "发布", "1", "alice", "A", {"Alice_1": "alice_1"}
        )
    )
    assert (root / "alice_1" / "data").is_file()
    folder_cache.database.update_mapping_data.assert_awaited_once_with(
        "1", "alice", "A"
    )


def test_repeated_label_only_changes_template_field(tmp_path):
    d = setup_download(tmp_path, True, False, ["desc", "nickname"])
    item = dict(id="7", type=_("视频"), desc="甲分享", nickname="乙")
    assert d.folder_renames([item], {"name": "甲", "mark": "A"}, "A", "乙") == {
        "甲分享_甲": "甲分享_乙"
    }


def test_failed_gallery_does_not_remove_existing_directories(tmp_path):
    d = setup_download(tmp_path, False, True, ["id"])
    root = tmp_path / "out"
    (root / "1").mkdir(parents=True)
    d.downloader_chart.side_effect = OSError("interrupted")
    data = [dict(id=i, desc="", type=_("图集")) for i in ("1", "2")]
    with pytest.raises(OSError):
        asyncio.run(d.batch_processing(data, root))
    assert (root / "1").is_dir()
    assert not (root / "2").exists()


def test_partial_folder_request_only_applies_supplied_options(tmp_path):
    from fastapi import FastAPI
    from src.application.main_server import APIServer

    server = APIServer.__new__(APIServer)
    server.server = FastAPI()
    p = Parameter.__new__(Parameter)
    p._Parameter__CHECK = {"gallery_folder": p.check_bool_false}
    p.set_settings_data = AsyncMock(
        side_effect=AssertionError("unexpected full update")
    )
    p.get_settings_data = lambda: {"gallery_folder": p.gallery_folder}
    p.split, p.name_length, p.desc_length = "_", 128, 64
    p.name_format, p.folder_name_format = ["id"], ["nickname"]
    p.folder_mode, p.gallery_folder = False, False
    p.root, p.console, p.logger = tmp_path, Mock(), Mock()
    server.parameter = p
    server.downloader = setup_download(tmp_path, False, False, [])
    server.cache = Cache(p, Mock(), False, False)
    server.setup_routes()
    handler = next(
        r.endpoint
        for r in server.server.routes
        if r.path == "/settings" and "POST" in r.methods
    )
    result = asyncio.run(handler(SettingsModel(gallery_folder=True)))
    assert result.gallery_folder is True
    assert server.downloader.gallery_folder is server.cache.gallery_folder is True
    assert server.cache.folder_keys == ["nickname"]
    p.set_settings_data.assert_not_awaited()
