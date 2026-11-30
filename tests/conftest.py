import os
from pathlib import Path
from tempfile import TemporaryDirectory

import nonebot
import pytest


_temp = TemporaryDirectory(prefix="xducraft-bilibili-tests-")
_root = Path(_temp.name)
_env = pytest.MonkeyPatch()
_env.setenv("XDUCRAFT_DATA_DIR", str(_root / "data"))
_env.setenv("XDUCRAFT_CONFIG_DB", str(_root / "configuration.sqlite3"))

_cwd = Path.cwd()
try:
    os.chdir(_root)
    nonebot.init(driver="~fastapi", _env_file=(), web_admin_enabled=False)
    assert nonebot.load_plugin("xducraft_bilibili") is not None
finally:
    os.chdir(_cwd)


def pytest_sessionfinish(session, exitstatus):
    from xducraft_bot.shared.config_store import close_databases
    close_databases()
    _env.undo()
    _temp.cleanup()


@pytest.fixture(autouse=True)
def fresh_config(tmp_path, monkeypatch):
    monkeypatch.setenv("XDUCRAFT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("XDUCRAFT_CONFIG_DB", str(tmp_path / "configuration.sqlite3"))
    yield
    from xducraft_bot.shared.config_store import close_databases
    close_databases()
