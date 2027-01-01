import platform
from os import fsencode
from unicodedata import name


def is_chinese_char(char: str) -> bool:
    return "CJK" in name(char, "")


def truncate_string(s: str, length: int = 64) -> str:
    count = 0
    result = ""
    for char in s:
        count += 2 if is_chinese_char(char) else 1
        if count > length:
            break
        result += char
    return result


def trim_string(s: str, length: int = 64) -> str:
    length = length // 2 - 2
    return f"{s[:length]}...{s[-length:]}" if len(s) > length else s


def beautify_string(
    s: str, length: int = 64, *, suffix: str = "", fallback: str = ""
) -> str:
    """折叠超长文本。用作文件名时，连同后缀超限则改用备用名称。"""
    count = 0
    for char in s:
        count += 2 if is_chinese_char(char) else 1
        if count > length:
            length //= 2
            start = truncate_string(s, length)
            end = truncate_string(s[::-1], length)[::-1]
            s = f"{start}...{end}"
            break
    if fallback and not _fits_filename(s + suffix):
        return fallback
    return s


def _fits_filename(filename: str) -> bool:
    """Windows 按 UTF-16 代码单元计数，其他系统按文件系统编码的字节数计数。"""
    try:
        if platform.system() == "Windows":
            return len(filename.encode("utf-16-le")) // 2 <= 255
        return len(fsencode(filename)) <= 255
    except UnicodeEncodeError:
        return False
