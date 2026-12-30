from asyncio import Semaphore, gather
from datetime import datetime
from pathlib import Path
from functools import cached_property
from re import fullmatch
from time import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Callable, Union

from aiofiles import open
from curl_cffi.requests import Response
from curl_cffi.requests.exceptions import HTTPError, RequestException
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)

from ..custom import (
    MAX_WORKERS,
    PROGRESS,
)
from ..tools import (
    DownloaderError,
    FakeProgress,
    Retry,
    beautify_string,
    format_size,
)
from ..translation import _
from ..transcription import Transcriber
from .storage import (
    DownloadSkipped,
    DownloadStorage,
    LowSpace,
    disk_errors,
    download_lock,
)

if TYPE_CHECKING:
    from curl_cffi.requests import AsyncSession

    from ..config import Parameter
    from ..manager import DownloadRecorder
    from ..module import FFMPEG
    from ..record import BaseLogger
    from ..tools import ColorfulConsole

__all__ = ["Downloader"]


class Downloader:
    semaphore = Semaphore(MAX_WORKERS)
    CONTENT_TYPE_MAP = {
        "image/png": "png",
        "image/jpeg": "jpeg",
        "image/webp": "webp",
        "video/mp4": "mp4",
        "video/quicktime": "mov",
        "audio/mp4": "m4a",
        "audio/mpeg": "mp3",
        "application/octet-stream": "mp4",
    }
    WRITE_BUFFER_SIZE = 1024 * 1024 * 100

    def __init__(
        self,
        params: "Parameter",
        server_mode: bool = False,
    ):
        self.parameter = params
        self.cleaner = params.CLEANER
        self.client: "AsyncSession" = params.client
        self.client_tiktok: "AsyncSession" = params.client_tiktok
        self.headers: dict = params.headers_download
        self.headers_tiktok: dict = params.headers_download_tiktok
        self.user_agent: str = params.user_agent
        self.user_agent_tiktok: str = params.user_agent_tiktok
        self.log: "BaseLogger" = params.logger
        self.console: "ColorfulConsole" = params.console
        self.root: Path = params.root
        self.folder_name: str = params.folder_name
        self.name_format: list[str] = params.name_format
        self.desc_length: int = params.desc_length
        self.name_length: int = params.name_length
        self.split: str = params.split
        self.folder_mode: bool = params.folder_mode
        self.music: bool = params.music
        self.dynamic_cover: bool = params.dynamic_cover
        self.static_cover: bool = params.static_cover
        # self.cookie = params.cookie
        # self.cookie_tiktok = params.cookie_tiktok
        self.proxy = params.proxy
        self.proxy_tiktok = params.proxy_tiktok
        self.download: bool = params.download
        self.max_size: int = params.max_size
        self.server_mode = server_mode
        self.chunk: int = params.chunk
        self.max_retry: int = params.max_retry
        self.recorder: "DownloadRecorder" = params.recorder
        self.timeout: int | float = params.timeout
        self.ffmpeg: "FFMPEG" = params.ffmpeg
        self.cache: Path = params.cache
        self.truncate: int = params.truncate
        self.transcriber = Transcriber(
            self.log,
            enabled=params.transcribe,
            model=params.transcription_model,
            language=params.transcription_language,
        )
        self.general_progress_object: Callable[..., Progress | FakeProgress] = (
            self.init_general_progress(
                server_mode,
            )
        )

    def init_general_progress(
        self,
        server_mode: bool = False,
    ) -> Callable[..., Progress | FakeProgress]:
        if server_mode:
            return self.__fake_progress_object
        return self.__general_progress_object

    @staticmethod
    def __fake_progress_object(
        *args,
        **kwargs,
    ) -> FakeProgress:
        return FakeProgress()

    def __general_progress_object(self) -> Progress:
        """文件下载进度条"""
        return Progress(
            TextColumn(
                "[progress.description]{task.description}",
                style=PROGRESS,
                justify="left",
            ),
            SpinnerColumn(),
            BarColumn(bar_width=20),
            "[progress.percentage]{task.percentage:>3.1f}%",
            "•",
            DownloadColumn(binary_units=True),
            "•",
            TimeRemainingColumn(),
            console=self.console,
            transient=True,
            expand=True,
        )

    def __live_progress_object(self) -> Progress:
        """直播下载进度条"""
        return Progress(
            TextColumn(
                "[progress.description]{task.description}",
                style=PROGRESS,
                justify="left",
            ),
            SpinnerColumn(),
            BarColumn(bar_width=20),
            "•",
            TransferSpeedColumn(),
            "•",
            TimeElapsedColumn(),
            console=self.console,
            transient=True,
            expand=True,
        )

    async def run(
        self,
        data: Union[list[dict], list[tuple]],
        type_: str,
        tiktok: bool = False,
        **kwargs,
    ) -> None:
        if not self.download or not data:
            return
        self.log.info(_("开始下载作品文件"))
        match type_:
            case "batch":
                await self.run_batch(data, tiktok, **kwargs)
            case "detail":
                await self.run_general(data, tiktok, **kwargs)
            case "music":
                await self.run_music(data, **kwargs)
            case "live":
                await self.run_live(data, tiktok, **kwargs)
            case _:
                raise ValueError

    async def run_batch(
        self,
        data: list[dict],
        tiktok: bool,
        mode: str = "",
        mark: str = "",
        user_id: str = "",
        user_name: str = "",
        mix_id: str = "",
        mix_title: str = "",
        collect_id: str = "",
        collect_name: str = "",
    ) -> None:
        root = self.storage_folder(
            mode,
            *self.data_classification(
                mode,
                mark,
                user_id,
                user_name,
                mix_id,
                mix_title,
                collect_id,
                collect_name,
            ),
        )
        await self.batch_processing(
            data,
            root,
            tiktok=tiktok,
        )

    async def run_general(
        self,
        data: list[dict],
        tiktok: bool,
        **kwargs,
    ) -> None:
        root = self.storage_folder(mode="detail")
        await self.batch_processing(
            data,
            root,
            tiktok=tiktok,
        )

    async def run_music(
        self,
        data: list[dict],
        **kwargs,
    ) -> None:
        root = self.root.joinpath("Music")
        tasks = []
        for i in data:
            name = self.generate_music_name(i)
            temp_root, actual_root = self.deal_folder_path(
                root,
                name,
                False,
            )
            self.download_music(
                tasks,
                name,
                i["id"],
                i,
                temp_root,
                actual_root,
                "download",
                True,
                type_=_("音乐"),
            )
        await self.downloader_chart(
            tasks, SimpleNamespace(), self.general_progress_object(), **kwargs
        )

    async def run_live(
        self,
        data: list[tuple],
        tiktok: bool = False,
        **kwargs,
    ) -> None:
        if not data or not self.download:
            return
        download_command = []
        self.generate_live_commands(
            data,
            download_command,
        )
        self.console.info(
            _("程序将会调用 ffmpeg 下载直播，关闭 DouK-Downloader 不会中断下载！"),
        )
        self.__download_live(download_command, tiktok)

    def generate_live_commands(
        self,
        data: list[tuple],
        commands: list,
        suffix: str = "mp4",
    ) -> None:
        root = self.root.joinpath("Live")
        root.mkdir(exist_ok=True)
        for i, f, m in data:
            name = self.cleaner.filter_name(
                f"{i['title']}{self.split}{i['nickname']}{self.split}{datetime.now():%Y-%m-%d %H.%M.%S}.{suffix}",
                f"{int(time())}{self.split}{datetime.now():%Y-%m-%d %H.%M.%S}.{suffix}",
            )
            path = root.joinpath(name)
            commands.append(
                (
                    m,
                    str(path.resolve()),
                )
            )

    def __download_live(
        self,
        commands: list,
        tiktok: bool,
    ) -> None:
        self.ffmpeg.download(
            commands,
            self.proxy_tiktok if tiktok else self.proxy,
            self.user_agent_tiktok if tiktok else self.user_agent,
        )

    async def batch_processing(self, data: list[dict], root: Path, **kwargs):
        count = SimpleNamespace(
            downloaded_image=set(),
            skipped_image=set(),
            downloaded_video=set(),
            skipped_video=set(),
            downloaded_live=set(),
            skipped_live=set(),
        )
        tasks = []
        for item in data:
            item["desc"] = beautify_string(
                item["desc"],
                self.desc_length,
            )
            name = self.generate_detail_name(item)
            temp_root, actual_root = self.deal_folder_path(
                root,
                name,
                self.folder_mode,
            )
            params = {
                "tasks": tasks,
                "name": name,
                "id_": item["id"],
                "item": item,
                "temp_root": temp_root,
                "actual_root": actual_root,
            }
            if (t := item["type"]) == _("图集"):
                await self.download_image(
                    **params,
                    type_=_("图集"),
                    skipped=count.skipped_image,
                )
            elif t == _("视频"):
                await self.download_video(
                    **params,
                    type_=_("视频"),
                    skipped=count.skipped_video,
                )
            elif t == _("实况"):
                await self.download_image(
                    suffix="mp4",
                    type_=_("实况"),
                    **params,
                    skipped=count.skipped_live,
                )
            else:
                raise DownloaderError
            self.download_music(
                **params,
                type=_("音乐"),
            )
            self.download_cover(**params)
        await self.downloader_chart(
            tasks, count, self.general_progress_object(), **kwargs
        )
        self.statistics_count(count)

    async def downloader_chart(
        self,
        tasks: list[tuple],
        count: SimpleNamespace,
        progress: Progress,
        semaphore: Semaphore = None,
        **kwargs,
    ):
        transcription_files = []
        count.completed_files = []
        primary = tuple(f"【{_(kind)}】" for kind in ("视频", "图集", "实况"))
        pending = {(task[3], task[4]) for task in tasks if task[3].startswith(primary)}
        with progress:
            tasks = [
                self.request_file(
                    *task,
                    count=count,
                    **kwargs,
                    progress=progress,
                    semaphore=semaphore,
                    transcription_files=transcription_files,
                )
                for task in tasks
            ]
            try:
                await gather(*tasks)
            finally:
                # 批次取消时也登记已完成的作品；主文件仍未齐全的作品留待下次。
                pending.difference_update(count.completed_files)
                incomplete = {id_ for _, id_ in pending}
                for show, id_ in count.completed_files:
                    if id_ and id_ not in incomplete:
                        await self.recorder.update_id(id_)
                        self.add_count(show, id_, count)
                del count.completed_files
        # 所有网络下载完成后再串行转写，不占用下载信号量。
        await self.transcriber.run(transcription_files)

    def deal_folder_path(
        self,
        root: Path,
        name: str,
        folder_mode: bool = False,
    ) -> tuple[Path, Path]:
        """生成文件的临时路径和目标路径"""
        root = self.create_detail_folder(root, name, folder_mode)
        root.mkdir(exist_ok=True)
        cache = self.cache.joinpath(name)
        actual = root.joinpath(name)
        return cache, actual

    async def is_downloaded(self, id_: str) -> bool:
        return await self.recorder.has_id(id_)

    @staticmethod
    def is_exists(path: Path) -> bool:
        return path.exists()

    async def is_skip(self, id_: str, path: Path) -> bool:
        return await self.is_downloaded(id_) or self.is_exists(path)

    async def download_image(
        self,
        tasks: list,
        name: str,
        id_: str,
        item: SimpleNamespace,
        skipped: set,
        temp_root: Path,
        actual_root: Path,
        suffix: str = "jpeg",
        type_: str = _("图集"),
    ) -> None:
        if not item["downloads"]:
            self.log.error(
                _("【{type}】{name} 提取文件下载地址失败，跳过下载").format(
                    type=type_, name=name
                )
            )
            return
        for index, img in enumerate(
            item["downloads"],
            start=1,
        ):
            if await self.is_downloaded(id_):
                skipped.add(id_)
                self.log.info(
                    _("【{type}】{name} 存在下载记录，跳过下载").format(
                        type=type_, name=name
                    )
                )
                break
            elif self.is_exists(p := actual_root.with_name(f"{name}_{index}.{suffix}")):
                self.log.info(
                    _("【{type}】{name}_{index} 文件已存在，跳过下载").format(
                        type=type_, name=name, index=index
                    )
                )
                self.log.info(f"文件路径: {p.resolve()}", False)
                skipped.add(id_)
                continue
            tasks.append(
                (
                    img,
                    temp_root.with_name(f"{name}_{index}.{suffix}"),
                    p,
                    f"【{type_}】{name}_{index}",
                    id_,
                    suffix,
                )
            )

    async def download_video(
        self,
        tasks: list[tuple],
        name: str,
        id_: str,
        item: SimpleNamespace,
        skipped: set,
        temp_root: Path,
        actual_root: Path,
        suffix: str = "mp4",
        type_: str = _("视频"),
    ) -> None:
        if not item["downloads"]:
            self.log.error(
                _("【{type}】{name} 提取文件下载地址失败，跳过下载").format(
                    type=type_, name=name
                )
            )
            return
        if await self.is_skip(
            id_,
            p := actual_root.with_name(
                f"{name}.{suffix}",
            ),
        ):
            self.log.info(
                _("【{type}】{name} 存在下载记录或文件已存在，跳过下载").format(
                    type=type_, name=name
                )
            )
            self.log.info(f"文件路径: {p.resolve()}", False)
            skipped.add(id_)
            return
        tasks.append(
            (
                item["downloads"],
                temp_root.with_name(f"{name}.{suffix}"),
                p,
                f"【{type_}】{name}",
                id_,
                suffix,
            )
        )

    def download_music(
        self,
        tasks: list,
        name: str,
        id_: str,
        item: dict,
        temp_root: Path,
        actual_root: Path,
        key: str = "music_url",
        switch: bool = False,
        suffix: str = "mp3",
        type_: str = _("音乐"),
        **kwargs,
    ) -> None:
        if self.check_deal_music(
            url := item[key],
            p := actual_root.with_name(f"{name}.{suffix}"),
            switch,
        ):
            tasks.append(
                (
                    url,
                    temp_root.with_name(f"{name}.{suffix}"),
                    p,
                    _("【{type}】{name}").format(
                        type=type_,
                        name=name,
                    ),
                    id_,
                    suffix,
                )
            )

    def download_cover(
        self,
        tasks: list,
        name: str,
        id_: str,
        item: SimpleNamespace,
        temp_root: Path,
        actual_root: Path,
        static_suffix: str = "jpeg",
        dynamic_suffix: str = "webp",
        **kwargs,
    ) -> None:
        if all(
            (
                self.static_cover,
                url := item["static_cover"],
                not self.is_exists(
                    p := actual_root.with_name(f"{name}.{static_suffix}")
                ),
            )
        ):
            tasks.append(
                (
                    url,
                    temp_root.with_name(f"{name}.{static_suffix}"),
                    p,
                    f"【封面】{name}",
                    id_,
                    static_suffix,
                )
            )
        if all(
            (
                self.dynamic_cover,
                url := item["dynamic_cover"],
                not self.is_exists(
                    p := actual_root.with_name(f"{name}.{dynamic_suffix}")
                ),
            )
        ):
            tasks.append(
                (
                    url,
                    temp_root.with_name(f"{name}.{dynamic_suffix}"),
                    p,
                    f"【动图】{name}",
                    id_,
                    dynamic_suffix,
                )
            )

    def check_deal_music(
        self,
        url: str,
        path: Path,
        switch: bool = False,
    ) -> bool:
        """未传入 switch 参数则判断音乐下载开关设置"""
        return all((switch or self.music, url, not self.is_exists(path)))

    async def request_file(self, url, temp, actual, *args, **kwargs) -> bool | None:
        async with download_lock(temp, actual):
            while True:
                try:
                    return await self._request_file(url, temp, actual, *args, **kwargs)
                except LowSpace as error:
                    if not await self.storage.retry(error):
                        return False
                except DownloadSkipped:
                    return False

    async def _write_cache(
        self,
        cache: Path,
        actual: Path,
        response: Response,
        content: int,
        position: int,
        progress: Progress,
        task_id,
    ) -> None:
        if response.status_code == 416:
            return
        with disk_errors(cache):
            self.storage.preflight(cache, actual, content, position)
            received = 0
            expected = content - position
            buffer = bytearray()
            async with open(cache, "ab" if position else "wb", buffering=0) as f:
                async for chunk in response.aiter_content(self.chunk):
                    received += len(chunk)
                    if expected and received > expected:
                        await self._stop_stream(response)
                        raise RequestException(_("响应数据超出声明长度"))
                    buffer.extend(chunk)
                    if len(buffer) >= self.WRITE_BUFFER_SIZE:
                        await self.storage.write(f, cache, buffer)
                        buffer = bytearray()
                    progress.update(task_id, advance=len(chunk))
                if not received or (expected and received != expected):
                    raise RequestException(_("响应为空或下载不完整"))
                if buffer:
                    await self.storage.write(f, cache, buffer)

    @staticmethod
    async def _stop_stream(response: Response) -> None:
        response.quit_now.set()
        await response.aclose()

    async def _response_info(
        self, url: str, cache: Path, position: int, response: Response, suffix: str
    ) -> tuple[int, str, int]:
        if response.status_code == 416:
            await self._stop_stream(response)
            # 大小相同不足以证明缓存完整，必须是上次验证后未能保存的文件。
            span = (response.headers.get("Content-Range") or "").strip().lower()
            if (
                position
                and span == f"bytes */{position}"
                and (saved := self.storage.completed_suffix(cache, url))
            ):
                return 0, saved, position
            self.log.warning(
                _("无法确认缓存完整，已保留 {path}，请检查后重试").format(path=cache)
            )
            raise DownloadSkipped

        response.raise_for_status()
        if response.status_code != 206:
            # 服务器忽略 Range，完整响应必须覆盖旧缓存。
            length, suffix = self._extract_content(response.headers, suffix)
            return length, suffix, 0

        span = fullmatch(
            r"bytes (\d+)-(\d+)/(\d+|\*)",
            (response.headers.get("Content-Range") or "").strip().lower(),
        )
        if span:
            start, end = int(span[1]), int(span[2])
            size = end - start + 1
            declared = response.headers.get("Content-Length")
            if (
                start == position
                and size > 0
                and (span[3] == "*" or int(span[3]) == end + 1)
                and (declared is None or str(size) == str(declared))
            ):
                suffix = self._extract_content(response.headers, suffix)[1]
                return size, suffix, position
        await self._stop_stream(response)
        raise RequestException(_("服务器返回的续传范围与缓存不符"))

    @Retry.retry
    async def _request_file(
        self,
        url: str,
        temp: Path,
        actual: Path,
        show: str,
        id_: str,
        suffix: str,
        count: SimpleNamespace,
        progress: Progress,
        headers: dict = None,
        tiktok=False,
        unknown_size=False,
        semaphore: Semaphore = None,
        transcription_files: list[Path] | None = None,
    ) -> bool | None:
        async with semaphore or self.semaphore:
            client = self.client_tiktok if tiktok else self.client
            headers = self.__adapter_headers(
                headers,
                tiktok,
            )
            self.__record_request_messages(
                show,
                url,
                headers,
            )
            try:
                # length, suffix = await self.__head_file(client, url, headers, suffix, )
                position = self.__update_headers_range(
                    headers,
                    temp,
                )
                response = await client.request(
                    "GET",
                    url,
                    headers=headers,
                    stream=True,
                )
                length, suffix, position = await self._response_info(
                    url,
                    temp,
                    position,
                    response,
                    suffix,
                )
                length += position
                self._record_response(
                    response,
                    show,
                    length,
                )
                match self._download_initial_check(
                    length,
                    unknown_size,
                    show,
                ):
                    case 1:
                        return await self.download_file(
                            temp,
                            actual.with_suffix(
                                f".{suffix}",
                            ),
                            show,
                            id_,
                            response,
                            length,
                            position,
                            count,
                            progress,
                            transcription_files,
                        )
                    case 0:
                        return True
                    case -1:
                        return False
                    case _:
                        raise DownloaderError
            except DownloadSkipped as skipped:
                if skipped.target is not None and length:
                    self.storage.remember(temp, url, skipped.target.suffix[1:])
                raise
            except LowSpace:
                raise
            except HTTPError as e:
                self.log.warning(
                    _("响应码异常: {error_repr}").format(error_repr=repr(e))
                )
                self.console.warning(
                    _(
                        "如果 TikTok 平台作品下载功能异常，请检查配置文件中 browser_info_tiktok 的 device_id 参数！"
                    ),
                )
                return False
            except RequestException as e:
                self.log.warning(_("网络异常: {error_repr}").format(error_repr=repr(e)))
                return False
            except Exception as e:
                self.log.error(
                    _(
                        "下载文件时发生预期之外的错误，请向作者反馈，错误信息: {error}"
                    ).format(error=repr(e)),
                )
                self.log.error(f"URL: {url}", False)
                self.log.error(f"Headers: {headers}", False)
                return False

    async def download_file(
        self,
        cache: Path,
        actual: Path,
        show: str,
        id_: str,
        response: Response,
        content: int,
        position: int,
        count: SimpleNamespace,
        progress: Progress,
        transcription_files: list[Path] | None = None,
    ) -> bool:
        task_id = progress.add_task(
            beautify_string(show, self.truncate),
            total=content or None,
            completed=position,
        )
        try:
            try:
                await self._write_cache(
                    cache, actual, response, content, position, progress, task_id
                )
            finally:
                progress.remove_task(task_id)
        except RequestException as e:
            self.log.warning(
                _("{show} 下载中断，错误信息：{error}").format(show=show, error=e)
            )
            # self.delete_file(cache)
            await self.recorder.delete_id(id_)
            return False
        except LowSpace:
            # curl_cffi 会在后台继续接收数据，等待用户输入前先停止本次传输。
            await self._stop_stream(response)
            raise
        await self.storage.save(cache, actual)
        if hasattr(count, "completed_files"):
            count.completed_files.append((show, id_))
            id_ = None
        self.log.info(_("{show} 文件下载成功").format(show=show))
        self.log.info(f"文件路径 {actual.resolve()}", False)
        if id_ is not None:
            await self.recorder.update_id(id_)
            self.add_count(show, id_, count)
        if transcription_files is not None and show.startswith(f"【{_('视频')}】"):
            transcription_files.append(actual)
        return True

    def __record_request_messages(
        self,
        show: str,
        url: str,
        headers: dict,
    ):
        self.log.info(f"{show} URL: {url}", False)
        # 请求头脱敏处理，不记录 Cookie
        desensitize = {k: v for k, v in headers.items() if k != "Cookie"}
        self.log.info(f"{show} Headers: {desensitize}", False)

    def __adapter_headers(
        self,
        headers: dict,
        tiktok: bool,
        *args,
        **kwargs,
    ) -> dict:
        return (headers or self.headers_tiktok if tiktok else self.headers).copy()

    @staticmethod
    def add_count(show: str, id_: str, count: SimpleNamespace):
        if show.startswith(f"【{_('图集')}】"):
            count.downloaded_image.add(id_)
        elif show.startswith(f"【{_('视频')}】"):
            count.downloaded_video.add(id_)
        elif show.startswith(f"【{_('实况')}】"):
            count.downloaded_live.add(id_)

    @staticmethod
    def data_classification(
        mode: str = "",
        mark: str = "",
        user_id: str = "",
        user_name: str = "",
        mix_id: str = "",
        mix_title: str = "",
        collect_id: str = "",
        collect_name: str = "",
    ) -> tuple[str, str]:
        match mode:
            case "post" | "favorite" | "collection":
                return user_id, mark or user_name
            case "mix":
                return mix_id, mark or mix_title
            case "collects":
                return collect_id, mark or collect_name
            case _:
                raise DownloaderError

    def storage_folder(
        self,
        mode: str = "",
        id_: str = "",
        name: str = "",
    ) -> Path:
        match mode:
            case "post":
                folder_name = _("UID{id_}_{name}_发布作品").format(id_=id_, name=name)
            case "favorite":
                folder_name = _("UID{id_}_{name}_喜欢作品").format(id_=id_, name=name)
            case "mix":
                folder_name = _("MID{id_}_{name}_合集作品").format(id_=id_, name=name)
            case "collection":
                folder_name = _("UID{id_}_{name}_收藏作品").format(id_=id_, name=name)
            case "collects":
                folder_name = _("CID{id_}_{name}_收藏夹作品").format(id_=id_, name=name)
            case "detail":
                folder_name = self.folder_name
            case _:
                raise DownloaderError
        folder = self.root.joinpath(folder_name)
        folder.mkdir(exist_ok=True)
        return folder

    def generate_detail_name(self, data: dict) -> str:
        """生成作品文件名称"""
        return beautify_string(
            self.cleaner.filter_name(
                self.split.join(data[i] for i in self.name_format),
                data["id"],
            ),
            length=self.name_length,
        )

    def generate_music_name(self, data: dict) -> str:
        """生成音乐文件名称"""
        return beautify_string(
            self.cleaner.filter_name(
                self.split.join(
                    data[i]
                    for i in (
                        "author",
                        "title",
                        "id",
                    )
                ),
                default=str(time())[:10],
            ),
            length=self.name_length,
        )

    @staticmethod
    def create_detail_folder(
        root: Path,
        name: str,
        folder_mode=False,
    ) -> Path:
        return root.joinpath(name) if folder_mode else root

    @staticmethod
    def delete(
        temp: "Path",
    ):
        if temp.is_file():
            temp.unlink()

    @cached_property
    def storage(self) -> DownloadStorage:
        return DownloadStorage(
            getattr(self, "parameter", None),
            getattr(self, "server_mode", True),
            self.log,
        )

    def delete_file(self, path: Path):
        path.unlink()
        self.log.info(_("{file_name} 文件已删除").format(file_name=path.name))

    def statistics_count(self, count: SimpleNamespace):
        self.log.info(
            _("下载视频作品 {downloaded_video_count} 个").format(
                downloaded_video_count=len(count.downloaded_video)
            ),
        )
        self.log.info(
            _("跳过视频作品 {skipped_count} 个").format(
                skipped_count=len(count.skipped_video)
            )
        )
        self.log.info(
            _("下载图集作品 {downloaded_image_count} 个").format(
                downloaded_image_count=len(count.downloaded_image)
            ),
        )
        self.log.info(
            _("跳过图集作品 {skipped_count} 个").format(
                skipped_count=len(count.skipped_image)
            )
        )
        self.log.info(
            _("下载实况作品 {downloaded_image_count} 个").format(
                downloaded_image_count=len(count.downloaded_live)
            ),
        )
        self.log.info(
            _("跳过实况作品 {skipped_count} 个").format(
                skipped_count=len(count.skipped_live)
            )
        )

    def _record_response(
        self,
        response: Response,
        show: str,
        length: int,
    ) -> None:
        self.log.info(f"{show} Response URL: {response.url}", False)
        self.log.info(f"{show} Response Code: {response.status_code}", False)
        self.log.info(f"{show} Response Headers: {response.headers}", False)
        self.log.info(
            f"{show} 文件大小 {format_size(length)}",
            False,
        )

    async def __head_file(
        self,
        client: "AsyncSession",
        url: str,
        headers: dict,
        suffix: str,
    ) -> tuple[int, str]:
        response = await client.head(
            url,
            headers=headers,
        )
        if response.status_code == 405:
            return 0, suffix
        response.raise_for_status()
        return self._extract_content(
            response.headers,
            suffix,
        )

    def _extract_content(
        self,
        headers: dict,
        suffix: str,
    ) -> tuple[int, str]:
        suffix = (
            self.__extract_type(
                headers.get("Content-Type"),
            )
            or suffix
        )
        length = headers.get(
            "Content-Length",
            0,
        )
        return int(length), suffix

    @staticmethod
    def __get_resume_byte_position(file: Path) -> int:
        return file.stat().st_size if file.is_file() else 0

    def __update_headers_range(
        self,
        headers: dict,
        file: Path,
        length: int = 0,
    ) -> int:
        position = self.__get_resume_byte_position(file)
        # if length and position >= length:
        #     self.delete(file)
        #     position = 0
        headers["Range"] = f"bytes={position}-"
        return position

    def __extract_type(self, content: str) -> str:
        if not (s := self.CONTENT_TYPE_MAP.get(content)):
            return self.__unknown_type(content)
        return s

    def __unknown_type(self, content: str) -> str:
        self.log.warning(_("未收录的文件类型：{content}").format(content=content))
        return ""

    def _download_initial_check(
        self,
        length: int,
        unknown_size: bool,
        show: str,
    ) -> int:
        if not length and not unknown_size:  # 响应内容大小判断
            self.log.warning(_("{show} 响应内容为空").format(show=show))
            return -1  # 执行重试
        if all(
            (
                self.max_size,
                length,
                length > self.max_size,
            )
        ):  # 文件下载跳过判断
            self.log.info(_("{show} 文件大小超出限制，跳过下载").format(show=show))
            return 0  # 跳过下载
        return 1  # 继续下载
