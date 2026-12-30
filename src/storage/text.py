import sys
from pathlib import Path
from typing import TYPE_CHECKING, Union

from ..translation import _

if TYPE_CHECKING:
    from typing import Iterable


def convert_to_string(function):
    async def _convert_to_string(self, data: Union["Iterable", list], *args, **kwargs):
        for index, value in enumerate(data):
            if isinstance(value, (int, float)):  # 如果值是数字（整型或浮点型）
                data[index] = str(value)  # 转换为字符串
            elif isinstance(value, list):  # 如果值是列表
                data[index] = " ".join(value)  # 将列表元素转换为字符串并连接
        return await function(self, data, *args, **kwargs)

    return _convert_to_string


class BaseTextLogger:
    def __init__(self, *args, interactive=True, **kwargs):
        self.field_keys = []
        self.interactive = interactive and bool(sys.stdin and sys.stdin.isatty())
        self.skipped = False

    def _with_retry(self, path: Path, operation):
        """仅处理文件被占用或权限不足。服务端和重定向输入不能等待终端回答。"""
        while not self.skipped:
            try:
                return operation()
            except PermissionError:
                if not self.interactive:
                    raise
                if self.console.input(
                    _(
                        "无法写入 {path}，请关闭占用该文件的程序或检查权限。"
                        "按回车重试，输入其他内容跳过本次文件写入："
                    ).format(path=path)
                ):
                    self.skipped = True

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb): ...

    @convert_to_string
    async def save(self, data: "Iterable", *args, **kwargs):
        # 数据保存方法入口
        if not self.skipped:
            return await self._save(data, *args, **kwargs)

    async def _save(self, data: "Iterable", *args, **kwargs): ...

    def _rename(self, root: Path, type_: str, old: str, new_: str) -> str:
        mark = new_.split("_", 1)
        if not old or mark[-1] == old:
            return new_
        mark[-1] = old
        old_file = root.joinpath(f"{'_'.join(mark)}.{type_}")
        new_file = root.joinpath(f"{new_}.{type_}")
        if old_file.exists() and not new_file.exists():
            self._with_retry(old_file, lambda: old_file.rename(new_file))
        return new_
