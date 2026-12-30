from asyncio import create_subprocess_exec, wait_for
from contextlib import suppress
from pathlib import Path
from re import IGNORECASE, compile
from sqlite3 import Error as DatabaseError
from stat import S_ISREG
from subprocess import DEVNULL

from ..manager import DownloadRecorder
from ..translation import _


VIDEO = compile(r"[1-9][0-9]{18}\.(mp4|mov)", IGNORECASE)


class _VideoChanged(Exception):
    pass


def _skip_directory(path: Path) -> bool:
    return (
        path.name.casefold() in {"cache", "music", "cover", "covers"}
        or path.is_symlink()
        or path.is_junction()
    )


def _videos(root: Path):
    if not root.is_dir():
        raise NotADirectoryError(root)
    if any(_skip_directory(p) for p in (root, *root.parents)):
        return

    def fail(error):
        raise error

    for folder, dirs, files in root.walk(on_error=fail, follow_symlinks=False):
        dirs[:] = [d for d in dirs if not _skip_directory(folder / d)]
        for name in files:
            if VIDEO.fullmatch(name):
                yield folder / name


def _file_stamp(path: Path):
    info = path.stat(follow_symlinks=False)
    if S_ISREG(info.st_mode) and info.st_size:
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


async def _check_video(path: Path, ffmpeg: str) -> bool:
    # 仅解码本地 MOV/MP4 的第一条非封面视频轨，不写出文件。
    # 区分文件读取失败和媒体无法解码，前者应停止整次预览。
    with path.open("rb") as file:
        file.read(1)
    command = [
        ffmpeg,
        "-nostdin",
        "-v",
        "error",
        "-xerror",
        "-abort_on",
        "empty_output",
        "-protocol_whitelist",
        "file",
        "-f",
        "mov",
        "-threads",
        "1",
        "-i",
        str(path),
        "-map",
        "0:V:0",
        "-f",
        "null",
        "-",
    ]
    process = await create_subprocess_exec(
        *command, stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL
    )
    try:
        return await wait_for(process.wait(), timeout=180) == 0
    except TimeoutError:
        return False
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()


async def _preview(root: Path, recorder: DownloadRecorder, ffmpeg: str):
    preview = {}
    known = set()
    for path in _videos(root):
        id_ = path.stem
        if id_ in known:
            continue
        if await recorder.has_id(id_):
            known.add(id_)
            continue
        if (stamp := _file_stamp(path)) and await _check_video(path, ffmpeg):
            preview[id_] = (path, stamp)
            known.add(id_)
    return preview


async def import_video_history(recorder: DownloadRecorder, ffmpeg: str | None):
    console = recorder.console
    if not recorder.switch:
        console.warning(_("作品下载记录功能已禁用！"))
        return
    if not ffmpeg:
        console.warning(_("请先配置 FFmpeg 以检查本地视频。"))
        return
    root = console.input(_("请输入本地视频目录，直接回车取消：")).strip().strip('"')
    if not root:
        return
    try:
        console.info(_("正在检查本地视频，文件较多时请耐心等待。"))
        preview = await _preview(Path(root).absolute(), recorder, ffmpeg)
        if not preview:
            console.info(_("没有可新增的作品下载记录。"))
            return
        ids = sorted(preview)
        console.info(_("将添加以下 {count} 个作品 ID：").format(count=len(ids)))
        console.print("\n".join(ids))
        if (
            console.input(_("确认追加下载记录请输入 YES，直接回车取消："))
            .strip()
            .upper()
            != "YES"
        ):
            return
        async with recorder.database.import_download_data(ids) as count:
            # 在提交前复核文件。预览后或插入期间的变化均会回滚整个批次。
            if any(_file_stamp(path) != stamp for path, stamp in preview.values()):
                raise _VideoChanged
        console.info(_("已新增 {count} 条作品下载记录。").format(count=count))
    except _VideoChanged:
        console.warning(_("视频文件已变化，请重新预览后再导入。"))
    except (OSError, ValueError, DatabaseError) as error:
        console.error(
            _("导入作品下载记录失败：{error}").format(error=error), markup=False
        )
