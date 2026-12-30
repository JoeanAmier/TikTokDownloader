import asyncio
import sqlite3
from pathlib import Path
from stat import S_IFLNK
from subprocess import TimeoutExpired
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from src.application import TikTokDownloader
from src.manager import Database, DownloadRecorder

FIRST = "7123456789012345678"
SECOND = "7234567890123456789"
OLD = "7345678901234567890"


@pytest.fixture
def menu(tmp_path, monkeypatch):
    monkeypatch.setattr("src.manager.database.VOLUME", tmp_path)
    terminal = TikTokDownloader.__new__(TikTokDownloader)
    terminal.console = Mock()
    terminal.database = Database()
    terminal.recorder = DownloadRecorder(terminal.database, True, terminal.console)
    terminal.parameter = SimpleNamespace(ffmpeg=SimpleNamespace(path="ffmpeg"))
    terminal.config = {"Record": 1, "Logger": 0}
    terminal._TikTokDownloader__update_menu()

    def verify(args, **kwargs):
        assert args[args.index("-protocol_whitelist") + 1] == "file"
        assert args[args.index("-map") + 1] == "0:V:0"
        path = Path(args[args.index("-i") + 1])
        if path.read_bytes() == b"timeout":
            raise TimeoutExpired(args, 180)
        return SimpleNamespace(returncode=int(path.read_bytes() != b"video"))

    terminal.verify = Mock(side_effect=verify)
    return terminal


def execute(menu, answers, setup=None):
    entries = menu._TikTokDownloader__function_menu
    assert entries[-1][1].__name__ == "import_works_ids"
    menu.console.input.side_effect = answers

    async def invoke():
        async with menu.database as db:
            await db.write_download_data(OLD)
            if setup:
                await setup(db)
            with patch("src.application.history.run", menu.verify):
                await menu.compatible(str(len(entries)))
            assert not db.database.in_transaction

    asyncio.run(invoke())
    connection = sqlite3.connect(menu.database.file)
    try:
        return {row[0] for row in connection.execute("SELECT ID FROM download_data")}
    finally:
        connection.close()


@pytest.mark.parametrize("answer", ["", "NO", "Y", "YES"])
def test_import_requires_confirmation_and_never_replaces_records(
    menu, tmp_path, answer
):
    root = tmp_path / "video folder"
    root.mkdir()
    for name in [FIRST + ".mp4", SECOND + ".MOV", OLD + ".mp4"]:
        (root / name).write_bytes(b"video")
    other = root / "other"
    other.mkdir()
    (other / (FIRST + ".mov")).write_bytes(b"video")
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    result = execute(menu, [f'"{root}"', answer])
    assert result == ({FIRST, SECOND, OLD} if answer == "YES" else {OLD})
    menu.console.print.assert_called_once_with(FIRST + "\n" + SECOND)
    assert menu.verify.call_count == 2
    assert all(path.read_bytes() == data for path, data in before.items())


def test_reject_ambiguous_names_cache_music_and_invalid_files(menu, tmp_path):
    for folder in ["Cache", "MUSIC", "Covers", "Cover"]:
        sub = tmp_path / folder
        sub.mkdir()
        (sub / (FIRST + ".mp4")).write_bytes(b"video")
    for filename in [
        FIRST + "_1.mp4",
        FIRST + ".mp4.part",
        FIRST + ".jpeg",
        FIRST + ".mp3",
        "clip" + FIRST + ".mp4",
        FIRST + "0.mov",
        FIRST[:-1] + ".mp4",
        "０" * 19 + ".mp4",
        "0" * 19 + ".mp4",
    ]:
        (tmp_path / filename).write_bytes(b"video")
    (tmp_path / (FIRST + ".mp4")).write_bytes(b"audio")
    (tmp_path / (FIRST + ".mov")).write_bytes(b"timeout")
    (tmp_path / (SECOND + ".mp4")).touch()
    assert execute(menu, [str(tmp_path)]) == {OLD}
    assert menu.verify.call_count == 2
    menu.console.print.assert_not_called()


@pytest.mark.parametrize("enabled,ffmpeg", [(False, "ffmpeg"), (True, None)])
def test_disabled_or_missing_ffmpeg(menu, enabled, ffmpeg):
    menu.recorder.switch = enabled
    menu.parameter.ffmpeg.path = ffmpeg
    assert execute(menu, []) == {OLD}
    menu.console.input.assert_not_called()
    menu.verify.assert_not_called()


def test_changed_video_cancels_whole_preview(menu, tmp_path):
    video = tmp_path / (FIRST + ".mp4")
    video.write_bytes(b"video")
    (tmp_path / (SECOND + ".mov")).write_bytes(b"video")

    def answers():
        yield str(tmp_path)
        video.write_bytes(b"changed")
        yield "YES"

    assert execute(menu, answers()) == {OLD}
    menu.console.warning.assert_called_once()


def test_sqlite_failure_rolls_back_every_new_id(menu, tmp_path):
    for key in [FIRST, SECOND]:
        (tmp_path / (key + ".mp4")).write_bytes(b"video")

    async def fail_second(db):
        await db.database.execute(f"""CREATE TRIGGER reject_second BEFORE INSERT ON download_data
            WHEN new.ID='{SECOND}' BEGIN SELECT RAISE(ABORT, 'offline'); END""")
        await db.database.commit()

    assert execute(menu, [str(tmp_path), "YES"], fail_second) == {OLD}
    menu.console.error.assert_called_once()


def test_excludes_linked_files_and_directories_and_nested_cache(
    menu, tmp_path, monkeypatch
):
    link = tmp_path / (FIRST + ".mp4")
    link.write_bytes(b"video")
    junction = tmp_path / "linked-folder"
    cache = tmp_path / "Cache" / "partial"
    for folder in (junction, cache):
        folder.mkdir(parents=True)
        (folder / (SECOND + ".mp4")).write_bytes(b"video")
    original = Path.stat

    def stat(path, *, follow_symlinks=True):
        if path == link and not follow_symlinks:
            return SimpleNamespace(st_mode=S_IFLNK)
        return original(path, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(Path, "is_junction", lambda path: path == junction)
    assert execute(menu, [str(tmp_path)]) == {OLD}
    assert execute(menu, [str(cache)]) == {OLD}
    menu.verify.assert_not_called()


def test_bad_directory_leaves_existing_history(menu, tmp_path):
    assert execute(menu, [str(tmp_path / "missing")]) == {OLD}
    menu.console.error.assert_called_once()
    menu.verify.assert_not_called()
