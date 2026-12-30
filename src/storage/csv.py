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

    def __init__(self, *args, title_type=(), **kwargs):
        super().__init__(*args, **kwargs)
        self._types = title_type

    def _rename(self, root: Path, type_: str, old: str, new_: str) -> str:
        try:
            return super()._rename(root, type_, old, new_)
        except FileNotFoundError:
            # 两个导出进程迁移同一旧文件时，另一个进程可能已先完成改名。
            if not root.is_dir() or not old:
                raise
            mark = new_.split("_", 1)
            mark[-1] = old
            if (root / f"{'_'.join(mark)}.{type_}").exists():
                raise
            return new_

    async def _save(self, data, *args, **kwargs):
        row = list(data)
        for index, (key, value) in enumerate(zip(self.field_keys, row)):
            if not isinstance(value, str) or not value:
                continue
            identifier = (
                key in self._identifiers
                and value.isascii()
                and value.isdecimal()
                and (len(value) > 15 or (len(value) > 1 and value.startswith("0")))
            )
            # 将可能被表格软件解释成表达式的文本也按字面值导出。
            text = index >= len(self._types) or self._types[index] == "TEXT"
            literal = value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(
                ("=", "+", "-", "@")
            )
            if identifier or (text and literal):
                row[index] = "'" + value
        await super()._save(row, *args, **kwargs)
