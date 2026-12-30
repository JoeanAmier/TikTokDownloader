import asyncio
import csv
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from openpyxl import load_workbook

from src.storage import RecordManager
from src.storage.csv import CSVLogger


LONG = "1234567890123456789"
PADDED = "0012345678901234567"


def export(root, mode, kind, rows, name="data", old=None):
    parameter = SimpleNamespace(
        root=root,
        storage_format=mode,
        CLEANER=SimpleNamespace(filter_name=lambda text, fallback: fallback),
    )
    folder, params, logger = RecordManager().run(parameter, type_=kind)
    record = logger(folder, console=Mock(), name=name, old=old, **params)

    async def write():
        async with record:
            for row in rows:
                await record.save([row.get(key, "") for key in record.field_keys])

    asyncio.run(write())
    return record.path


def read(path):
    with path.open(encoding=CSVLogger.encode, newline="") as stream:
        return list(csv.reader(stream))


@pytest.mark.parametrize(
    "kind,keys",
    [
        ("detail", ["id", "uid", "sec_uid", "unique_id", "uri"]),
        ("mix", ["id"]),
        ("search_general", ["id"]),
        ("comment", ["cid", "uid", "reply_id", "reply_to_reply_id"]),
        ("user", ["unique_id", "short_id", "uid"]),
        ("search_user", ["unique_id", "short_id", "uid"]),
        ("search_live", ["room_id", "uid", "short_id"]),
        ("hot", ["sentence_id"]),
    ],
)
def test_text_mode_protects_identifier_columns_only(tmp_path, kind, keys):
    params = RecordManager.LoggerParams[kind]
    fields = params["field_keys"]
    rows = [dict.fromkeys(keys, value) for value in (int(LONG), PADDED)]
    for row in rows:
        row.update(desc=PADDED, text=LONG, digg_count=LONG, nickname=LONG)
    raw = export(tmp_path, "csv", kind, rows)
    original = raw.read_bytes()
    text = export(tmp_path, "csv_text", kind, rows)
    assert text.name == "data.text.csv"
    assert raw.name == "data.csv" and raw.read_bytes() == original
    header, *data = read(text)
    assert header == params["title_line"]
    assert len(data) == 2
    for key in fields:
        col = fields.index(key)
        values = [str(row.get(key, "")) for row in rows]
        if key in keys:
            assert params["title_type"][col] == "TEXT"
            values = ["'" + value for value in values]
        assert [entry[col] for entry in data] == values


def test_repeated_export_and_rename_stay_separate_from_plain_csv(tmp_path):
    old = export(tmp_path, "csv", "detail", [{"id": PADDED}], "123_old")
    original = old.read_bytes()
    values = ["0", "001", "1" * 15, "1" * 16, "U123", "'" + LONG, ""]
    export(tmp_path, "csv_text", "detail", [{"id": values[0]}], "123_old")
    text = export(
        tmp_path,
        "csv_text",
        "detail",
        [{"id": x} for x in values[1:]],
        "123_new",
        "old",
    )
    assert old.read_bytes() == original
    assert not (old.parent / "123_old.text.csv").exists()
    assert text.name == "123_new.text.csv"
    index = RecordManager.detail_keys.index("id")
    assert [row[index] for row in read(text)] == [
        "作品ID",
        "0",
        "'001",
        "1" * 15,
        "'" + "1" * 16,
        "U123",
        "'" + LONG,
        "",
    ]


def test_plain_csv_and_xlsx_preserve_original_values(tmp_path):
    rows = [{"cid": int(LONG)}, {"cid": PADDED}]
    index = RecordManager.comment_keys.index("cid")
    raw = export(tmp_path, "csv", "comment", rows)
    assert [row[index] for row in read(raw)[1:]] == [LONG, PADDED]
    book = load_workbook(export(tmp_path, "xlsx", "comment", rows))
    try:
        assert [
            (cell.value, cell.data_type)
            for cell in list(book.active.columns)[index][1:]
        ] == [(LONG, "s"), (PADDED, "s")]
    finally:
        book.close()


def test_text_mode_uses_literal_text_without_changing_numeric_columns(tmp_path):
    fields = RecordManager.LoggerParams["detail"]["field_keys"]
    data = [
        "=note",
        "+contact",
        "-draft",
        "@name",
        "   =notes",
        "\tcolumn",
        "'already text",
    ]
    rows = [dict(desc=item, digg_count=-1) for item in data]
    plain = read(export(tmp_path, "csv", "detail", rows))[1:]
    text = read(export(tmp_path, "csv_text", "detail", rows))[1:]
    assert [r[fields.index("desc")] for r in plain] == data
    assert [r[fields.index("desc")] for r in text] == [
        *("'" + item for item in data[:-1]),
        data[-1],
    ]
    assert {r[fields.index("digg_count")] for r in text} == {"-1"}


def test_append_writes_only_one_utf8_signature(tmp_path, monkeypatch):
    monkeypatch.setattr(CSVLogger, "encode", "utf-8-sig")
    for _ in range(4):
        path = export(tmp_path, "csv_text", "detail", [{"id": LONG}])
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf") and raw.count(b"\xef\xbb\xbf") == 1
    assert len(read(path)) == 5


def test_text_mode_handles_old_file_already_moved(tmp_path, monkeypatch):
    from pathlib import Path

    original = export(tmp_path, "csv_text", "detail", [{"id": PADDED}], "123_old")
    moved = original.with_name("123_other.text.csv")
    rename = Path.rename

    def concurrent_rename(path, target):
        if path == original:
            rename(path, moved)
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", concurrent_rename)
    fresh = export(tmp_path, "csv_text", "detail", [{"id": LONG}], "123_new", "old")
    col = RecordManager.LoggerParams["detail"]["field_keys"].index("id")
    assert read(moved)[1][col] == "'" + PADDED
    assert read(fresh)[1][col] == "'" + LONG
