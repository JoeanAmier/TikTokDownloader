from pathlib import Path
from typing import TYPE_CHECKING

from ..tools import Retry
from ..translation import _

if TYPE_CHECKING:
    from ..config import Parameter
    from .database import Database

__all__ = ["Cache"]


class Cache:
    def __init__(
        self,
        parameter: "Parameter",
        database: "Database",
        mark: bool,
        name: bool,
    ):
        self.console = parameter.console
        self.log = parameter.logger  # 日志记录对象
        self.database = database
        self.root = parameter.root  # 作品文件保存根目录
        self.configure_folders(parameter)
        self.mark = mark
        self.name = name

    def configure_folders(self, parameter: "Parameter") -> None:
        self.mark = "mark" in parameter.name_format
        self.name = "nickname" in parameter.name_format
        self.folder_keys = parameter.folder_name_format or parameter.name_format
        self.gallery_folder = parameter.gallery_folder

    async def update_cache(
        self,
        solo_mode: bool,
        prefix: str,
        suffix: str,
        id_: str,
        name: str,
        mark: str,
        folder_changes: dict[str, str] | None = None,
    ):
        if d := await self.has_cache(id_):
            if not self.__check_file(
                solo_mode,
                prefix,
                suffix,
                id_,
                name,
                mark,
                d,
                folder_changes,
            ):
                return
        data = (
            id_,
            name,
            mark,
        )
        await self.database.update_mapping_data(*data)
        self.log.info(f"更新缓存数据: {', '.join(data)}", False)

    async def has_cache(self, id_: str) -> dict:
        return await self.database.read_mapping_data(id_)

    def __check_file(
        self,
        solo_mode: bool,
        prefix: str,
        suffix: str,
        id_: str,
        name: str,
        mark: str,
        data: dict,
        folder_changes: dict[str, str] | None,
    ) -> bool:
        if not (
            old_folder := self.root.joinpath(
                f"{prefix}{id_}_{data['mark'] or data['name']}_{suffix}"
            )
        ).is_dir():
            self.log.info(f"{old_folder} 文件夹不存在，自动跳过", False)
            return True
        root = old_folder
        if data["mark"] != mark:
            root = self.root.joinpath(f"{prefix}{id_}_{mark}_{suffix}")
            if root.is_symlink() or (root.exists() and not old_folder.samefile(root)):
                return False
        # 先处理作品目录。若有目录被占用，保留原账号路径和缓存，供下次重试。
        if folder_changes:
            for old, new in folder_changes.items():
                source = old_folder / old
                if source.is_dir() and not source.is_symlink():
                    if not self.__move_folder(source, old_folder / new):
                        return False
        if root != old_folder and not self.__move_folder(old_folder, root):
            return False
        for key, value, files, field in (
            ("mark", mark, self.mark, "mark"),
            ("name", name, self.name, "nickname"),
        ):
            folders = folder_changes is None and field in self.folder_keys
            if data[key] != value and data[key] and (files or folders):
                self.__scan_file(solo_mode, root, name, mark, data, key, files, folders)
        return True

    def __move_folder(self, source: Path, target: Path) -> bool:
        if source.parent != target.parent or target.is_symlink():
            return False
        if target.exists():
            # Windows 上仅大小写不同的两个名称可能指向同一目录。
            return source.samefile(target)
        self.__rename(source, target, _("文件夹"))
        if source.exists() or not target.is_dir():
            return False
        self.log.info(f"文件夹 {source} 重命名为 {target}", False)
        return True

    def __scan_file(
        self,
        solo_mode: bool,
        root: Path,
        name: str,
        mark: str,
        data: dict,
        key: str,
        rename_files: bool,
        rename_folders: bool,
    ):
        if not root.is_dir():
            return
        if solo_mode or self.gallery_folder:
            for folder in list(root.iterdir()):
                if not folder.is_dir() or folder.is_symlink():
                    continue
                if rename_folders and data[key] in folder.name:
                    target = folder.name.replace(
                        data[key], name if key == "name" else mark, 1
                    )
                    if self.__move_folder(folder, root / target):
                        folder = root / target
                if rename_files and folder.is_dir():
                    self.__batch_rename(folder, folder.iterdir(), mark, name, key, data)
        if not solo_mode and rename_files:
            self.__batch_rename(root, root.iterdir(), mark, name, key, data)

    def __batch_rename(
        self,
        root: Path,
        files,
        mark: str,
        name: str,
        key: str,
        data: dict,
    ):
        for old_file in files:
            if not old_file.is_file() or (s := data[key]) not in old_file.name:
                continue
            self.__rename_file(root, old_file, s, mark, name, key)

    def __rename_file(
        self,
        root: Path,
        old_file: Path,
        keywords: str,
        mark: str,
        name: str,
        field: str,
    ):
        new_file = root.joinpath(
            old_file.name.replace(keywords, {"name": name, "mark": mark}[field], 1)
        )
        if new_file.parent != root or new_file.exists():
            return False
        self.__rename(
            old_file,
            new_file,
            _("文件"),
        )
        self.log.info(f"文件 {old_file} 重命名为 {new_file}", False)
        return True

    @Retry.retry_limited
    def __rename(
        self,
        old_: Path,
        new_: Path,
        type_=_("文件"),
    ) -> bool:
        try:
            old_.rename(new_)
            return True
        except PermissionError as e:
            self.console.error(
                _("{type} {old}被占用，重命名失败: {error}").format(
                    type=type_, old=old_, error=e
                ),
            )
            return False
        except FileExistsError as e:
            self.console.error(
                _("{type} {new}名称重复，重命名失败: {error}").format(
                    type=type_, new=new_, error=e
                ),
            )
            return False
        except OSError as e:
            self.console.error(
                _("处理{type} {old}时发生预期之外的错误: {error}").format(
                    type=type_, old=old_, error=e
                ),
            )
            return True
