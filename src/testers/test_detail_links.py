import asyncio
from contextlib import nullcontext
from io import StringIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from rich.console import Console

from src.application.main_terminal import TikTok
from src.config.parameter import Parameter
from src.downloader import Downloader
from src.link import Extractor, ExtractorTikTok
from src.tools import Cleaner


def make_cli():
    app = TikTok.__new__(TikTok)
    app.parameter = SimpleNamespace()
    app.console = Console(file=StringIO(), color_system=None, width=92)
    app.logger = Mock()
    app.links = Extractor.__new__(Extractor)
    app.links_tiktok = ExtractorTikTok.__new__(ExtractorTikTok)
    for links in (app.links, app.links_tiktok):
        links.requester = Mock(run=AsyncMock(side_effect=lambda text, proxy: text))
    app.downloader = Mock(run=AsyncMock())
    app.handle_detail_single = AsyncMock(
        side_effect=lambda proc, c, p, key: {"id": key}
    )
    app.extractor = Mock(run=AsyncMock(side_effect=lambda rows, recorder, tiktok: rows))
    return app


def test_mixed_urls_reserve_positions_for_missing_and_filtered_work():
    cli = make_cli()
    cli.handle_detail_single.side_effect = lambda proc, c, p, key: (
        None if key.endswith("4") else {"id": key}
    )
    cli.extractor.run.side_effect = lambda rows, recorder, tiktok: [
        r for r in rows if not r["id"].endswith("5")
    ]
    text = """
    https://www.iesdouyin.com/share/video/1000000000000000001/
    https://example.invalid/unsupported
    https://www.douyin.com/video/1000000000000000003
    https://www.douyin.com/video/1000000000000000004
    https://www.douyin.com/note/1000000000000000005
    https://www.douyin.com/user/abc?modal_id=1000000000000000006
    https://www.douyin.com/video/1000000000000000003
    """
    asyncio.run(cli._process_detail_links(text, False, None))
    cli.downloader.run.assert_awaited_once()
    items = cli.downloader.run.call_args.args[0]
    assert [(i["link_index"], i["id"][-1]) for i in items] == [
        ("1", "1"),
        ("3", "3"),
        ("6", "6"),
    ]
    assert cli.logger.warning.call_count == 3
    assert "7/7" in cli.console.file.getvalue()


@pytest.mark.parametrize("tiktok", [True, False])
def test_download_begins_before_processing_all_urls(tiktok):
    cli = make_cli()
    events = []
    raw = []

    def fetched(proc, c, p, key):
        events.append(key)
        result = {"id": key}
        raw.append(result)
        return result

    cli.handle_detail_single.side_effect = fetched
    cli.downloader.run.side_effect = lambda *args, **kwargs: events.append("download")
    stem = (
        "https://www.tiktok.com/@example/video/"
        if tiktok
        else "https://www.douyin.com/video/"
    )
    ids = [str(1000000000000000000 + i) for i in range(1, 22)]
    asyncio.run(
        cli._process_detail_links("\n\n".join(stem + i for i in ids), tiktok, None)
    )
    assert events == ids[:10] + ["download"] + ids[10:20] + ["download"] + ids[20:] + [
        "download"
    ]
    assert all("link_index" not in row for row in raw)
    calls = cli.downloader.run.await_args_list
    assert all(c.kwargs["tiktok"] is tiktok and c.args[1] == "detail" for c in calls)
    assert [i["link_index"] for c in calls for i in c.args[0]] == [
        f"{i:02}" for i in range(1, 22)
    ]


def test_tiktok_txt_opens_the_recorder_once_and_passes_platform_flag():
    cli = make_cli()
    record = object()
    cli.txt_inquire = Mock(
        return_value="https://www.tiktok.com/@test/photo/1000000000000000001"
    )
    cli.record = Mock()
    cli.record.run.return_value = (
        None,
        {},
        lambda *args, **kwargs: nullcontext(record),
    )
    cli._TikTok__function_detail_tiktok = [("txt", cli._TikTok__detail_txt_tiktok)]
    asyncio.run(cli.detail_interactive_tiktok("1"))
    cli.record.run.assert_called_once()
    assert cli.extractor.run.call_args.args[1] is record
    assert cli.downloader.run.call_args.kwargs["tiktok"] is True


def test_index_is_opt_in_and_other_modes_keep_their_names():
    params = Parameter.__new__(Parameter)
    params.logger = Mock()
    d = Downloader.__new__(Downloader)
    d.name_length = 128
    d.split = "_"
    d.cleaner = Cleaner()
    d.name_format = params._Parameter__check_name_format("link_index id")
    assert d.generate_detail_name({"link_index": "004", "id": "77"}) == "004_77"
    assert d.generate_detail_name({"id": "77"}) == "77"
    d.name_format = ["id"]
    assert d.generate_detail_name({"link_index": "004", "id": "77"}) == "77"


def test_no_recognized_links_and_bad_text_file(tmp_path):
    cli = make_cli()
    asyncio.run(cli._process_detail_links("no links", False, None))
    cli.downloader.run.assert_not_awaited()
    cli.links.requester.run.assert_not_awaited()
    file = tmp_path / "utf8.txt"
    file.write_bytes(b"\xff")
    cli.console = Mock()
    cli.console.input.return_value = str(file)
    assert cli.txt_inquire() == ""
    assert cli.logger.warning.call_count == 2


@pytest.mark.parametrize("tiktok", [True, False])
def test_duplicates_across_batches_keep_first_successful_position(tiktok):
    cli = make_cli()
    stem = (
        "https://www.tiktok.com/@example/video/"
        if tiktok
        else "https://www.douyin.com/video/"
    )
    first, retry = "1000000000000000001", "1000000000000000002"
    events = []

    def fetch(proc, c, p, key):
        events.append(key)
        if key == retry and events.count(key) == 1:
            return None
        return {"id": key}

    cli.handle_detail_single.side_effect = fetch
    ids = [first, retry] + [first] * 9 + [retry, retry]
    text = "\n".join(stem + key for key in ids)
    asyncio.run(cli._process_detail_links(text, tiktok, None))
    assert events == [first, retry, retry]
    batches = cli.downloader.run.await_args_list
    assert [c.args[0] for c in batches] == [
        [{"id": first, "link_index": "01"}],
        [{"id": retry, "link_index": "12"}],
    ]
    assert cli.logger.warning.call_count == 1
    assert "13/13" in cli.console.file.getvalue()

    # 去重范围仅限于这次输入。
    asyncio.run(cli._process_detail_links(stem + first, tiktok, None))
    assert cli.downloader.run.await_args.args[0] == [{"id": first, "link_index": "1"}]
