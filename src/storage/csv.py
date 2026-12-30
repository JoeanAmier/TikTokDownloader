from csv import writer
from os.path import getsize
from pathlib import Path
from platform import system
from typing import TYPE_CHECKING

from .text import BaseTextLogger

if TYPE_CHECKING:
    from ..tools import ColorfulConsole

__all__ = ["CSVLogger", "CSVTextLogger"]


class CSVLogger(BaseTextLogger):
    """CSV 格式保存数据"""

    _extension = "csv"
    encode = "UTF-8-SIG" if system() == "Windows" else "UTF-8"

    def __init__(
        self,
        root: Path,
        title_line: tuple,
        field_keys: tuple,
        console: "ColorfulConsole",
        old=None,
        name="Download",
        *args,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.console = console
        self.file = None  # 文件对象
        self.writer = None  # CSV对象
        self.name = self._rename(root, self._extension, old, name)  # 文件名称
        self.path = root.joinpath(f"{self.name}.{self._extension}")  # 文件路径
        self.title_line = title_line  # 标题行
        self.field_keys = field_keys

    async def __aenter__(self):
        self.file = self.path.open("a", encoding=self.encode, newline="")
        self.writer = writer(self.file)
        await self.title()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        self.file.close()

    async def title(self):
        if getsize(self.path) == 0:
            # 如果文件没有任何数据，则写入标题行
            await self.save(self.title_line)

    async def _save(self, data, *args, **kwargs):
        self.writer.writerow(data)


class CSVTextLogger(CSVLogger):
    """单独导出供表格软件打开的 CSV，避免修改普通 CSV 中的原始标识符。"""

    _extension = "text.csv"
    _identifiers = {
        "id",
        "uid",
        "sec_uid",
        "unique_id",
        "short_id",
        "cid",
        "reply_id",
        "reply_to_reply_id",
        "room_id",
        "sentence_id",
        "uri",
    }

    async def _save(self, data, *args, **kwargs):
        row = list(data)
        for index, (key, value) in enumerate(zip(self.field_keys, row)):
            if (
                key in self._identifiers
                and isinstance(value, str)
                and value.isascii()
                and value.isdecimal()
                and (len(value) > 15 or (len(value) > 1 and value.startswith("0")))
            ):
                row[index] = "'" + value
        await super()._save(row, *args, **kwargs)
