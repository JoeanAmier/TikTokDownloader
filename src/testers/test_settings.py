import json
from unittest.mock import Mock

import pytest

from src.config import Settings


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_read_utf8_settings_with_or_without_bom(tmp_path, encoding):
    root = tmp_path / "Volume"
    root.mkdir()
    settings = Settings(root, Mock())
    settings.encode = "UTF-8"  # 模拟 Linux 下的默认写入编码
    data = {**settings.default, "folder_name": "测试目录"}
    raw = json.dumps(data, ensure_ascii=False).encode(encoding)
    settings.path.write_bytes(raw)

    assert settings.read() == data
    settings.console.error.assert_not_called()
    assert settings.path.read_bytes() == raw
