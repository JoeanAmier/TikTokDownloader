import errno
import shutil
import sys
from asyncio import Lock, to_thread
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager, suppress
from hashlib import sha256
from pathlib import Path
from weakref import WeakValueDictionary

from aiofiles import open
from aiofiles.tempfile import NamedTemporaryFile

from ..tools import format_size
from ..translation import _


_path_locks: WeakValueDictionary[Path, Lock] = WeakValueDictionary()


@asynccontextmanager
async def download_lock(cache: Path, target: Path):
    # Range 起点、读写、最终保存需要同一把锁。重叠批次也按固定顺序加锁。
    paths = {cache.resolve()}
    if isinstance(target, Path):
        # 响应头可能改变扩展名，同目录同主文件名的候选路径也需要互斥。
        paths.add(target.with_suffix("").resolve())
    async with AsyncExitStack() as stack:
        for path in sorted(paths):
            await stack.enter_async_context(_path_locks.setdefault(path, Lock()))
        yield


def _marker(cache: Path) -> Path:
    # 只在完整文件因空间不足未能发布时记录，文件名不能超过文件系统限制。
    key = sha256(cache.name.encode()).hexdigest()
    return cache.with_name(f".{key}.complete")


def _fingerprint(cache: Path, url: str, suffix: str) -> str:
    meta = cache.stat()
    fields = (url, suffix, meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns)
    return sha256(repr(fields).encode()).hexdigest()


class LowSpace(Exception):
    def __init__(self, path: Path, required: int = 0, free: int = 0):
        self.path = path
        self.required = required
        message = _("磁盘空间不足，暂停写入 {path}").format(path=path)
        if required:
            message += _("（可用 {free}，含预留空间至少需要 {required}）").format(
                free=format_size(free), required=format_size(required)
            )
        super().__init__(message)


@contextmanager
def disk_errors(path: Path):
    # 检查和实际写入之间，其他程序也可能占用剩余空间。
    try:
        yield
    except OSError as error:
        if error.errno in (
            errno.ENOSPC,
            getattr(errno, "EDQUOT", errno.ENOSPC),
        ) or getattr(error, "winerror", None) in (39, 112):
            raise LowSpace(path) from error
        raise


def same_disk(cache: Path, actual: Path) -> bool:
    return cache.parent.stat().st_dev == actual.parent.stat().st_dev


class DownloadStorage:
    def __init__(self, params, server_mode: bool, log):
        self.log = log
        self.params = params
        self.server_mode = server_mode
        self._write_lock = Lock()
        self._prompt_lock = Lock()

    def check(self, path: Path, size: int) -> None:
        required = max(size, 1) + getattr(self.params, "min_free_space", 0) * 1024**2
        free = shutil.disk_usage(path.parent).free
        if free < required:
            raise LowSpace(path, required, free)

    def preflight(self, cache: Path, actual: Path, content: int, position: int) -> None:
        self.check(cache, content - position)
        if not same_disk(cache, actual):
            self.check(actual, content)

    async def retry(self, error: LowSpace) -> bool:
        self.log.warning(str(error))
        if (
            self.server_mode
            or not sys.stdin
            or not sys.stdin.isatty()
            or not self.params.console.is_terminal
        ):
            return False
        queued = self._prompt_lock.locked()
        async with self._prompt_lock:
            # 等待其他任务提问时，用户可能已经清理了磁盘。
            if (
                queued
                and error.required
                and shutil.disk_usage(error.path.parent).free >= error.required
            ):
                return True
            try:
                answer = await to_thread(
                    self.params.console.input,
                    _(
                        "请清理 {path} 所在磁盘后按回车重试，输入其他字符跳过此文件："
                    ).format(path=error.path),
                )
            except (EOFError, OSError):
                return False
            return not answer

    async def write(self, stream, path: Path, data: bytes | bytearray) -> None:
        # 并发任务不能依据同一份剩余容量同时写入。无缓冲写入也可能只完成一部分。
        async with self._write_lock:
            remaining = memoryview(data)
            while remaining:
                self.check(path, len(remaining))
                written = await stream.write(remaining)
                if not written:
                    raise LowSpace(path)
                remaining = remaining[written:]

    def remember(self, cache: Path, url: str, suffix: str) -> None:
        # 不保存链接，不重读大文件。记录失败时仍保留缓存，但不自动认定完整。
        try:
            fingerprint = _fingerprint(cache, url, suffix)
            _marker(cache).write_text(f"{suffix} {fingerprint}", encoding="ascii")
        except OSError as error:
            self.log.warning(_("无法标记完整缓存：{error}").format(error=error))

    @staticmethod
    def completed_suffix(cache: Path, url: str) -> str | None:
        try:
            with _marker(cache).open(encoding="ascii") as stream:
                suffix, _, fingerprint = stream.read(100).partition(" ")
            if suffix.isalnum() and fingerprint == _fingerprint(cache, url, suffix):
                return suffix
        except (OSError, UnicodeError):
            pass
        return None

    async def save(self, cache: Path, actual: Path) -> None:
        while True:
            try:
                with disk_errors(actual):
                    await self._move(cache, actual)
                with suppress(OSError):
                    _marker(cache).unlink(missing_ok=True)
                return
            except LowSpace as error:
                if not await self.retry(error):
                    raise DownloadSkipped(actual) from error

    async def _move(self, cache: Path, actual: Path) -> None:
        if same_disk(cache, actual):
            try:
                cache.replace(actual)
                return
            except OSError as error:
                if error.errno != errno.EXDEV:
                    raise

        # 跨盘时先写到目标目录的临时文件，避免残缺的成品被下次下载误判为已完成。
        self.check(actual, cache.stat().st_size)
        staged = None
        try:
            async with (
                open(cache, "rb") as src,
                NamedTemporaryFile(dir=actual.parent, delete=False, buffering=0) as dst,
            ):
                staged = Path(dst.name)
                while chunk := await src.read(1024**2):
                    await self.write(dst, actual, chunk)
            staged.replace(actual)
        finally:
            if staged is not None:
                staged.unlink(missing_ok=True)
        cache.unlink()


class DownloadSkipped(Exception):
    """明确跳过，不进入网络重试。"""

    def __init__(self, target: Path | None = None):
        self.target = target
