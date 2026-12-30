import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from src.config.parameter import Parameter
from src.downloader import Downloader
from src.extract.extractor import Extractor
from src.tools import Cleaner


def configured(keys, split="_"):
    params = Parameter.__new__(Parameter)
    params.logger = Mock()
    d = Downloader.__new__(Downloader)
    d.name_format = params._Parameter__check_name_format(keys)
    d.split = params._Parameter__check_split(split)
    d.cleaner = Cleaner()
    d.name_length = 128
    return d


def test_number_and_handle_fields():
    d = configured("unique_id create_timestamp title resolution")
    data = dict(
        id="123",
        uid="19",
        unique_id="xiaolin",
        title="山间日落",
        create_timestamp=1700000000,
        width=1080,
        height=1920,
    )
    assert d.generate_detail_name(data) == "xiaolin_1700000000_山间日落_1080x1920"
    assert d.generate_detail_name(dict(id="123", uid="19", height=-1, width=-1)) == "19"
    assert d.generate_detail_name(dict(id=123)) == "123"
    assert (
        d.generate_detail_name(dict(id="123", title="周末", width=None, height="0"))
        == "周末"
    )


def test_legacy_name_hash_separator_and_unknown_keys():
    d = configured("create_time create_timestamp", "#")
    assert (
        d.generate_detail_name(
            dict(id="9", create_time="20231212", create_timestamp=1702339200)
        )
        == "20231212#1702339200"
    )
    assert configured("typo").name_format == ["create_time", "type", "nickname", "desc"]
    assert (
        configured("nickname desc").generate_detail_name(
            dict(id="9", nickname="甲", desc="旅行 #风景")
        )
        == "甲_旅行 #风景"
    )


def test_title_does_not_replace_description():
    e = Extractor.__new__(Extractor)
    e.cleaner = Cleaner()
    e.date_format = "%Y%m%d"
    e._Extractor__classifying_detail = AsyncMock()
    e._Extractor__classifying_detail_tiktok = Mock()
    first, second = {}, {}
    data = SimpleNamespace(
        aweme_id="123", create_time=1700000000, item_title="来自标题", desc="描述 #话题"
    )
    asyncio.run(e._Extractor__extract_detail_info(first, data))
    assert first["title"] == "来自标题"
    assert first["desc"] == "描述 #话题"
    e._Extractor__extract_detail_info_tiktok(
        second,
        SimpleNamespace(id="321", createTime=1700000000, desc="C# 入门 #编程\n第二行"),
    )
    assert second["title"] == "C# 入门"
    assert second["create_timestamp"] == first["create_timestamp"] == 1700000000
    assert e.work_title(SimpleNamespace(desc="标题\n正文")) == "标题"
    assert e.work_title(SimpleNamespace(desc="#只有话题")) == ""
    assert (
        e.work_title(SimpleNamespace(imagePost=SimpleNamespace(title="图集"))) == "图集"
    )


def test_extracted_fields_reach_filename_without_modifying_data():
    e = Extractor(
        SimpleNamespace(
            logger=Mock(),
            date_format="%Y%m%d",
            CLEANER=Cleaner(),
            download=False,
            original_quality=False,
            client=None,
            max_retry=0,
        )
    )
    record = SimpleNamespace(field_keys=["id", "desc"], save=AsyncMock())
    addr = dict(
        width=1080,
        height=1920,
        data_size=200,
        url_list=["https://example.invalid/v"] * 5,
    )
    data = dict(
        aweme_id="123",
        item_title="标题",
        desc="正文 #话题",
        create_time=1700000000,
        author=dict(uid="22", unique_id="xiaolin", nickname="昵称"),
        video=dict(bit_rate=[dict(FPS=25, bit_rate=1234, play_addr=addr)]),
    )
    (item,) = asyncio.run(e.run([data], record))
    d = configured("unique_id create_timestamp title resolution")
    assert d.generate_detail_name(item) == "xiaolin_1700000000_标题_1080x1920"
    record.save.assert_awaited_once_with(["123", "正文 #话题"])
    assert item["desc"] == "正文 #话题"


def test_only_description_fallback_strips_separate_hashtags():
    title = Extractor.work_title
    assert title(SimpleNamespace(item_title="  ", desc="C#入门 #开发")) == "C#入门"
    assert (
        title(SimpleNamespace(title="标题 #1\n后续内容", desc="描述"))
        == "标题 #1 后续内容"
    )
    assert (
        title(SimpleNamespace(item_title=123, imagePost=SimpleNamespace(title="作品")))
        == "作品"
    )
    assert title(SimpleNamespace(desc="Issue#123 #开发")) == "Issue#123"


def test_alternative_extractor_preserves_optional_dimensions():
    from src.module.tiktok_unofficial import DetailTikTokExtractor

    e = DetailTikTokExtractor(SimpleNamespace(date_format="%Y%m%d", CLEANER=Cleaner()))
    d = configured("id resolution")
    for fields in (
        {"width": 720, "height": 1280},
        {"video": {"width": 720, "height": 1280}},
        {},
    ):
        item = {}
        e.extract_detail_tiktok(
            item,
            Extractor.generate_data_object(
                dict(id="10", title="标题", create_time=1700000000, **fields)
            ),
        )
        assert d.generate_detail_name(item) == ("10_720x1280" if fields else "10")


def test_equal_names_do_not_share_cache_or_video(tmp_path):
    from src.translation import _

    params = Mock(
        name_format=["title", "resolution"],
        name_length=32,
        desc_length=64,
        split="_",
        CLEANER=Cleaner(),
        cache=tmp_path / "cache",
        transcribe=False,
        folder_mode=False,
        music=False,
        static_cover=False,
        dynamic_cover=False,
    )
    params.recorder.has_id = AsyncMock(return_value=False)
    d = Downloader(params, server_mode=True)
    d.downloader_chart = AsyncMock()
    items = [
        dict(
            id=key,
            type=_("视频"),
            title=title,
            desc="",
            downloads=key,
            static_cover="",
            dynamic_cover="",
            music_url="",
        )
        for key, title in (("1", "同名"), ("3", "同名_2"), ("2", "同名"))
    ]
    asyncio.run(d.batch_processing(items, tmp_path))
    tasks = d.downloader_chart.await_args.args[0]
    assert len(tasks) == len({t[1] for t in tasks}) == len({t[2] for t in tasks}) == 3
    assert tasks[0][2].name == "同名.mp4"
    assert tasks[1][2].name == "同名_2.mp4"
    assert tasks[2][1].name == tasks[2][2].name
    assert tasks[2][2].stem.endswith("_2_2")

    for item in items:
        item.update(title="a" * 80, width=720, height=1280)
    asyncio.run(d.batch_processing(items, tmp_path))
    names = [t[2].stem for t in d.downloader_chart.await_args.args[0]]
    assert len(set(names)) == 3
    assert names[1].endswith("_3") and len(names[1]) <= d.name_length

    # 各作品目录独立，缓存仍共用同一路径。
    folders = iter(["A", "B", "C"])
    d.deal_folder_path = lambda root, name, *args, **kwargs: (
        d.cache / name,
        root / next(folders) / name,
    )
    d.name_length = 12
    for i, item in enumerate(items):
        item.update(id=str(10**18 + i), title="track", width=0)
    asyncio.run(d.batch_processing(items, tmp_path))
    tasks = d.downloader_chart.await_args.args[0]
    assert len({t[2].parent for t in tasks}) == len({t[1] for t in tasks}) == 3
    assert all(
        t[1].name == t[2].name and len(t[1].stem) <= d.name_length for t in tasks
    )
