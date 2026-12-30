from hashlib import file_digest
from pathlib import Path
from shutil import copymode
from threading import Lock
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING

from openpyxl import Workbook, load_workbook
from openpyxl.utils.exceptions import IllegalCharacterError

from ..translation import _
from .text import BaseTextLogger

if TYPE_CHECKING:
    from ..tools import ColorfulConsole

__all__ = ["XLSXLogger"]

_publish_lock = Lock()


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
        self.target = self.path.resolve()
        self.original = None
        try:
            # Excel 可能允许只读。用同一个可写句柄读取内容，避免重试时沿用旧版本。
            stream = self.target.open("r+b")
        except FileNotFoundError:
            return Workbook()
        with stream:
            self.original = file_digest(stream, "sha256").digest()
            stream.seek(0)
            return load_workbook(stream)

    def _version(self):
        try:
            with self.target.open("rb") as stream:
                return file_digest(stream, "sha256").digest()
        except FileNotFoundError:
            return None

    def _publish(self, pending):
        # 同一进程的两次并发导出不能同时通过检查。外部编辑则尽量保留两份。
        with _publish_lock:
            if self.path.resolve() != self.target or self._version() != self.original:
                self.console.warning(
                    _("{path} 已被修改，采集结果另存至 {file}。").format(
                        path=self.path, file=pending
                    )
                )
                return True
            if self.original is not None:
                copymode(self.target, pending)
            pending.replace(self.target)
            return False

    def _save_book(self):
        # 只对最后的替换步骤重试，不重复写行或截断原工作簿。
        pending = None
        keep = False
        try:
            with NamedTemporaryFile(
                dir=self.target.parent, prefix="Export-", suffix=".xlsx", delete=False
            ) as tmp:
                pending = Path(tmp.name)
                self.book.save(tmp)
            keep = self._with_retry(self.path, lambda: self._publish(pending))
        finally:
            if pending and not keep:
                pending.unlink(missing_ok=True)

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self.book is None:
            return
        try:
            if exc_type is None:
                self._with_retry(self.path, self._save_book)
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
