from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING

from openpyxl import Workbook, load_workbook
from openpyxl.utils.exceptions import IllegalCharacterError

from ..translation import _
from .text import BaseTextLogger

if TYPE_CHECKING:
    from ..tools import ColorfulConsole

__all__ = ["XLSXLogger"]


class XLSXLogger(BaseTextLogger):
    """XLSX 格式保存数据"""

    __type = "xlsx"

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
        self.book = None  # XLSX数据簿
        self.sheet = None  # XLSX数据表
        self.name = self._rename(root, self.__type, old, name)  # 文件名称
        self.path = root.joinpath(f"{self.name}.{self.__type}")
        self.title_line = title_line  # 标题行
        self.field_keys = field_keys

    async def __aenter__(self):
        self.book = self._with_retry(self.path, self._open_book)
        if self.book is None:
            return self
        self.sheet = self.book.active
        self.title()
        return self

    def _open_book(self):
        self.original = self._version()
        if self.original is None:
            return Workbook()
        # Excel 打开工作簿时可能允许只读，先确认可写，重试后再读入最新内容。
        with self.path.open("r+b") as stream:
            return load_workbook(stream)

    def _version(self):
        try:
            info = self.path.stat()
        except FileNotFoundError:
            return None
        return info.st_mtime_ns, info.st_size

    def _publish(self, pending):
        if self._version() != self.original:
            self.console.warning(
                _("{path} 已被修改，采集结果另存至 {file}。").format(
                    path=self.path, file=pending
                )
            )
            return True
        pending.replace(self.path)
        return False

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self.book is None:
            return
        try:
            if exc_type is None:
                # 输出过程中也可能被打开。只重试替换文件，不重复写行或截断原工作簿。
                with NamedTemporaryFile(
                    dir=self.path.parent, prefix="Export-", suffix=".xlsx", delete=False
                ) as tmp:
                    pending = Path(tmp.name)
                keep = False
                try:
                    self.book.save(pending)
                    keep = self._with_retry(self.path, lambda: self._publish(pending))
                finally:
                    if not keep:
                        pending.unlink(missing_ok=True)
        finally:
            self.book.close()

    def title(self):
        if not self.sheet["A1"].value:
            # 如果文件没有任何数据，则写入标题行
            for col, value in enumerate(self.title_line, start=1):
                self.sheet.cell(row=1, column=col, value=value)

    async def _save(self, data, *args, **kwargs):
        try:
            self.sheet.append(data)
        except IllegalCharacterError as e:
            self.console.warning(
                _("数据包含非法字符，保存数据失败：{error}").format(error=e)
            )
        except Exception as e:
            self.console.error(_("保存数据发生异常：{error}").format(error=e))
