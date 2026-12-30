import asyncio
from copy import deepcopy
from csv import reader
from unittest.mock import AsyncMock, Mock

import pytest
from curl_cffi.requests.exceptions import RequestException

from src.application.main_terminal import TikTok
from src.config import Parameter, Settings
from src.downloader import Downloader
from src.extract import Extractor
from src.manager import Cache, Database, DownloadRecorder
from src.models.account import Account
from src.models.settings import Settings as SettingsModel
from src.storage import RecordManager
from src.translation import _


@pytest.fixture
def app(tmp_path, monkeypatch):
    root = tmp_path / "app"
    root.mkdir()
    monkeypatch.setattr("src.config.parameter.VOLUME", root)
    monkeypatch.setattr("src.manager.database.VOLUME", root)
    monkeypatch.setattr("src.config.parameter.create_client", Mock())
    monkeypatch.setattr("src.config.parameter.get_ua_sync", Mock(return_value="test"))
    monkeypatch.setattr(
        Parameter, "check_objects_from_external_py", Mock(return_value=(None, None))
    )
    monkeypatch.setattr("src.application.main_terminal.suspend", AsyncMock())
    config = deepcopy(Settings.default)
    config.update(
        name_format="desc",
        storage_format="csv",
        browser_info={},
        browser_info_tiktok={},
        max_retry=0,
        original_quality=False,
    )
    db = Database()
    params = Parameter(
        Mock(),
        Mock(STATE_KEY="test"),
        Mock(),
        Mock(),
        recorder=DownloadRecorder(db, True, Mock()),
        **config,
    )
    terminal = TikTok.__new__(TikTok)
    terminal.parameter = params
    terminal.logger = params.logger
    terminal.console = params.console
    terminal.database = db
    terminal.extractor = Extractor(params)
    terminal.record = RecordManager()
    terminal.downloader = Downloader(params, server_mode=True)
    terminal.cache = Cache(params, db, False, False)
    terminal.check_sec_user_id = AsyncMock(side_effect=lambda url, tiktok: url)
    terminal.get_user_info_data = AsyncMock(
        side_effect=lambda *args, sec_user_id: dict(
            uid=sec_user_id, sec_uid=sec_user_id, nickname="同名"
        )
    )

    async def fetch(sec_user_id, **kwargs):
        video = dict(
            bit_rate=[
                dict(
                    FPS=30,
                    bit_rate=512,
                    play_addr=dict(
                        data_size=3, width=512, height=512, url_list=[sec_user_id]
                    ),
                )
            ]
        )
        return (
            [
                dict(
                    aweme_id=sec_user_id,
                    create_time=1700000000,
                    desc="demo",
                    video=video,
                )
            ],
            None,
            None,
        )

    async def request(method, url, **kwargs):
        async def chunks(size):
            yield url.encode()

        return Mock(
            headers={"Content-Type": "video/mp4", "Content-Length": str(len(url))},
            status_code=200,
            aiter_content=chunks,
        )

    terminal._get_account_data = AsyncMock(side_effect=fetch)
    params.client.request = AsyncMock(side_effect=request)
    return terminal


def run_batch(app, *entries):
    app.accounts = Parameter.check_urls_params(list(entries))

    async def run():
        async with app.database:
            await app.account_detail_batch()

    asyncio.run(run())


def folder(root, uid, mark="同名"):
    return root / f"UID{uid}_{mark}_{_('发布作品')}"


def test_same_name_distinct_roots_and_default(app, tmp_path):
    parent = tmp_path / "volumes"
    old = parent / "Data" / "existing"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"keep")
    first, second, default = parent / "one", parent / "two", app.parameter.root
    run_batch(
        app,
        dict(url="101", path=str(first)),
        dict(url="102", path=str(second)),
        dict(url="103", path=""),
        dict(url="104"),
        dict(url="105", enable=False, path=str(parent / "disabled")),
    )
    for root, uid in [
        (first, "101"),
        (second, "102"),
        (default, "103"),
        (default, "104"),
    ]:
        assert (folder(root, uid) / "demo.mp4").read_bytes() == uid.encode()
        metadata = root / "Data" / f"{folder(root, uid).name}.csv"
        with metadata.open(encoding="utf-8-sig", newline="") as stream:
            header, row = reader(stream)
        assert len(header) == len(row)
        assert uid in row and "demo" in row
        if root != default:
            assert not (default / "Data" / metadata.name).exists()
    assert not folder(default, "101").exists()
    assert old.read_bytes() == b"keep"
    assert not (parent / "disabled").exists()
    assert app.parameter.root == app.downloader.root == app.cache.root == default
    assert app.downloader.cache == app.parameter.cache
    assert app.accounts[0].path == str(first)
    assert all(
        "path" not in call.kwargs for call in app._get_account_data.await_args_list
    )


def test_each_root_keeps_its_own_rename_history(app, tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    run_batch(
        app,
        dict(url="101", path=str(first), mark="甲"),
        dict(url="101", path=str(second), mark="乙"),
    )
    run_batch(app, dict(url="101", path=str(first), mark="丙"))
    assert (folder(first, "101", "丙") / "demo.mp4").read_bytes() == b"101"
    assert not folder(first, "101", "甲").exists()
    assert folder(second, "101", "乙").is_dir()
    app.parameter.client.request.assert_awaited_once()


def test_rename_existing_directory_from_previous_global_root(app, tmp_path):
    original = app.parameter.root
    custom = tmp_path / "selected"
    for root in [original, custom]:
        old = folder(root, "101", "旧")
        old.mkdir(parents=True)
        (old / "existing").write_bytes(b"keep")

    async def setup():
        async with app.database:
            await app.database.update_mapping_data("101", "同名", "旧")

    asyncio.run(setup())
    run_batch(app, dict(url="101", path=str(custom), mark="新"))
    assert (folder(custom, "101", "新") / "existing").read_bytes() == b"keep"
    assert (folder(original, "101", "旧") / "existing").read_bytes() == b"keep"


def test_invalid_paths_are_skipped_and_batch_continues(app, tmp_path):
    existing = tmp_path / "file"
    existing.write_bytes(b"keep")
    invalid = [
        "relative",
        str(existing),
        str(existing / "child"),
        ["not a path"],
        "invalid\0path",
    ]
    run_batch(
        app,
        *[dict(url=str(i), path=p) for i, p in enumerate(invalid)],
        dict(url="ok", path=str(tmp_path / "ok")),
    )
    assert existing.read_bytes() == b"keep"
    assert app.logger.warning.call_count >= len(invalid)
    assert app._get_account_data.await_count == 1
    assert (folder(tmp_path / "ok", "ok") / "demo.mp4").is_file()


def test_cache_from_interrupted_account_is_not_reused_elsewhere(app, tmp_path):
    app.downloader.WRITE_BUFFER_SIZE = 1
    requests = []

    async def request(method, url, headers, **kwargs):
        requests.append((url, headers["Range"]))

        async def chunks(size):
            if len(requests) == 1:
                yield b"1"
                raise RequestException("offline")
            yield b"01" if url == "101" else b"102"

        resume = len(requests) == 3
        return Mock(
            headers={
                "Content-Type": "video/mp4",
                "Content-Length": "2" if resume else "3",
                "Content-Range": "bytes 1-2/3",
            },
            status_code=206 if resume else 200,
            aiter_content=chunks,
            quit_now=asyncio.Event(),
            aclose=AsyncMock(),
        )

    app.parameter.client.request = AsyncMock(side_effect=request)
    a, b = tmp_path / "one", tmp_path / "two"
    run_batch(
        app,
        dict(url="101", path=str(a)),
        dict(url="102", path=str(b)),
        dict(url="101", path=str(a)),
    )
    assert requests == [("101", "bytes=0-"), ("102", "bytes=0-"), ("101", "bytes=1-")]
    for root, uid in [(a, "101"), (b, "102")]:
        assert (folder(root, uid) / "demo.mp4").read_bytes() == uid.encode()


def test_path_is_only_available_in_local_douyin_config(app, tmp_path):
    assert Settings.default["accounts_urls"][0]["path"] == ""
    path = tmp_path / "ignored"
    entry = dict(url="abc", path=str(path))
    assert (
        "path"
        not in SettingsModel(accounts_urls=[entry]).model_dump()["accounts_urls"][0]
    )
    assert "path" not in Account(sec_user_id="abc", path=str(path)).model_dump()
    app.accounts_tiktok = Parameter.check_urls_params([entry])
    app.deal_account_detail = AsyncMock(return_value=True)
    asyncio.run(app.account_detail_batch_tiktok())
    assert "path" not in app.deal_account_detail.await_args.kwargs
    assert not path.exists()
