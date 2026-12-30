import asyncio
import csv
import os
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from openpyxl import Workbook, load_workbook

from src.storage.csv import CSVLogger
from src.storage.xlsx import XLSXLogger


def export(logger, fail=False):
    async def run():
        async with logger as record:
            await record.save(["123"])
            if fail:
                raise ValueError("stop")

    asyncio.run(run())


def setup(monkeypatch, tmp_path, cls, **kwargs):
    monkeypatch.setattr(sys, "stdin", Mock(isatty=lambda: True))
    return cls(tmp_path, ("编号",), ("id",), Mock(), name="账号", **kwargs)


def lock(monkeypatch, path, method):
    original = getattr(Path, method)
    state = {"locked": True}

    def call(self, *args, **kwargs):
        if state["locked"] and (self == path or (args and args[0] == path)):
            raise PermissionError(path)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, method, call)
    return state


@pytest.mark.parametrize(
    "cls,method", [(CSVLogger, "open"), (XLSXLogger, "open"), (XLSXLogger, "replace")]
)
@pytest.mark.parametrize("retry", [False, True])
def test_busy_export(monkeypatch, tmp_path, cls, method, retry):
    log = setup(monkeypatch, tmp_path, cls)
    if cls is XLSXLogger:
        book = Workbook()
        book.active.append(["编号"])
        book.save(log.path)
        book.close()
    else:
        log.path.write_text("编号\n", encoding=log.encode)
    original = log.path.read_bytes()
    state = lock(monkeypatch, log.path, method)

    def answer(prompt):
        assert str(log.path) in prompt
        state["locked"] = False
        return "" if retry else "s"

    log.console.input.side_effect = answer
    export(log)
    log.console.input.assert_called_once()
    assert list(tmp_path.iterdir()) == [log.path]
    if not retry:
        assert log.path.read_bytes() == original
    elif cls is CSVLogger:
        with log.path.open(encoding=log.encode, newline="") as stream:
            assert list(csv.reader(stream)) == [["编号"], ["123"]]
    else:
        book = load_workbook(log.path)
        assert list(book.active.values) == [("编号",), ("123",)]
        book.close()


def test_external_edit_is_not_overwritten(tmp_path, monkeypatch):
    log = setup(monkeypatch, tmp_path, XLSXLogger)

    async def run():
        async with log as record:
            await record.save(["123"])
            other = Workbook()
            other.active.append(["用户刚刚保存的数据"])
            other.save(log.path)
            other.close()

    asyncio.run(run())
    book = load_workbook(log.path)
    assert book.active["A1"].value == "用户刚刚保存的数据"
    book.close()
    (saved,) = tmp_path.glob("Export-*.xlsx")
    assert saved.name in log.console.warning.call_args.args[0]
    book = load_workbook(saved)
    assert book.active["A2"].value == "123"
    book.close()


def test_noninteractive_does_not_prompt(tmp_path, monkeypatch):
    log = setup(monkeypatch, tmp_path, CSVLogger, interactive=False)
    lock(monkeypatch, log.path, "open")
    with pytest.raises(PermissionError):
        export(log)
    log.console.input.assert_not_called()


def test_error_in_collection_is_not_swallowed(tmp_path, monkeypatch):
    log = setup(monkeypatch, tmp_path, XLSXLogger)
    with pytest.raises(ValueError, match="stop"):
        export(log, True)
    assert not log.path.exists()
    log.console.input.assert_not_called()


def test_skip_busy_rename_does_not_split_export(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "stdin", Mock(isatty=lambda: True))
    old = tmp_path / "UID_旧.csv"
    old.write_text("编号\n", encoding=CSVLogger.encode)
    lock(monkeypatch, old, "rename")
    console = Mock()
    console.input.return_value = "s"
    log = CSVLogger(tmp_path, ("编号",), ("id",), console, old="旧", name="UID_新")
    export(log)
    assert str(old) in console.input.call_args.args[0]
    assert list(tmp_path.iterdir()) == [old]


def test_existing_export_changed_at_same_size_and_timestamp(tmp_path, monkeypatch):
    log = setup(monkeypatch, tmp_path, XLSXLogger)
    other = tmp_path / "new.xlsx"
    for path, value in [(log.path, "before"), (other, "edited")]:
        book = Workbook()
        book.active.append([value])
        book.save(path)
        book.close()
    size = max(log.path.stat().st_size, other.stat().st_size)
    changed = other.read_bytes().ljust(size, b"\0")
    log.path.write_bytes(log.path.read_bytes().ljust(size, b"\0"))
    metadata = log.path.stat()

    async def run():
        async with log as record:
            await record.save(["123"])
            log.path.write_bytes(changed)
            os.utime(log.path, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))

    asyncio.run(run())
    assert log.path.read_bytes() == changed
    (saved,) = tmp_path.glob("Export-*.xlsx")
    book = load_workbook(saved)
    assert list(book.active.values) == [("before",), ("123",)]
    book.close()


def test_server_record_manager_cannot_prompt_for_comments_or_details(
    tmp_path, monkeypatch
):
    from src.storage import RecordManager

    monkeypatch.setattr(sys, "stdin", Mock(isatty=lambda: True))
    params = Mock(root=tmp_path, storage_format="csv")
    params.CLEANER.filter_name.return_value = "Data"
    for mode in ("detail", "comment", "user"):
        root, options, logger = RecordManager(interactive=False).run(params, type_=mode)
        assert logger(root, console=Mock(), **options).interactive is False
        assert RecordManager().run(params, type_=mode)[1]["interactive"] is True
