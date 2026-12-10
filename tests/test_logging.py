"""Startup logging discovers integration modules without importing them."""

import logging
import sys
from pathlib import Path

import pytest

from ucapi_framework import BaseIntegrationDriver


@pytest.fixture(autouse=True)
def logging_state(monkeypatch):
    """Keep logger levels and entry-point metadata local to each test."""
    monkeypatch.delenv("UC_LOG_LEVEL", raising=False)
    monkeypatch.setattr(sys.modules["__main__"], "__package__", "")
    levels = {
        name: logger.level
        for name, logger in logging.Logger.manager.loggerDict.items()
        if isinstance(logger, logging.Logger)
    }
    yield
    for name, logger in logging.Logger.manager.loggerDict.items():
        if isinstance(logger, logging.Logger):
            logger.setLevel(levels.get(name, logging.NOTSET))


def test_defaults_discover_entry_directory_without_imports(
    tmp_path, monkeypatch, caplog
):
    entry = tmp_path / "integration"
    entry.mkdir()
    for filename in ("driver.py", "device.py", "logging_probe.py"):
        (entry / filename).write_text("raise RuntimeError('must not import')\n")
    (entry / "ignored.txt").touch()
    (entry / "nested").mkdir()
    (entry / "nested" / "nested_probe.py").touch()
    monkeypatch.setattr(sys.modules["__main__"], "__file__", str(entry / "driver.py"))
    monkeypatch.chdir(tmp_path)
    root = logging.getLogger()
    original_level, original_handlers = root.level, list(root.handlers)

    BaseIntegrationDriver.configure_logging()

    for name in ("driver", "device", "logging_probe", "__main__"):
        assert logging.getLogger(name).level == logging.DEBUG
        logging.getLogger(name).debug("Debug from %s", name)
        assert f"Debug from {name}" in caplog.text
    assert "logging_probe" not in sys.modules
    assert logging.getLogger("nested_probe").level == logging.NOTSET
    assert root.level == original_level
    assert root.handlers == original_handlers


def test_directory_override_ignores_entry_and_working_directories(
    tmp_path, monkeypatch
):
    selected = tmp_path / "selected"
    selected.mkdir()
    (selected / "selected_probe.py").touch()
    monkeypatch.setattr(
        sys.modules["__main__"], "__file__", str(tmp_path / "driver.py")
    )
    monkeypatch.chdir(tmp_path)

    BaseIntegrationDriver.configure_logging(directory=selected, default_level="info")

    assert logging.getLogger("selected_probe").level == logging.INFO
    assert logging.getLogger("__main__").level == logging.INFO


def test_explicit_files_replace_discovery_and_accept_paths(tmp_path):
    (tmp_path / "unselected_probe.py").touch()
    logging.getLogger("unselected_probe").setLevel(logging.WARNING)

    BaseIntegrationDriver.configure_logging(
        files=["driver.py", Path("device.py"), "media_player.py"],
        directory=tmp_path,
        default_level="INFO",
    )

    for name in ("driver", "device", "media_player", "__main__"):
        assert logging.getLogger(name).level == logging.INFO
    assert logging.getLogger("unselected_probe").level == logging.WARNING


@pytest.mark.parametrize("level", [" warning ", "ERROR"])
def test_environment_level_overrides_default(monkeypatch, level):
    monkeypatch.setenv("UC_LOG_LEVEL", level)
    BaseIntegrationDriver.configure_logging(files=["device.py"], default_level="INFO")
    expected = logging.getLevelNamesMapping()[level.strip().upper()]
    assert logging.getLogger("device").level == expected
    assert logging.getLogger("__main__").level == expected


def test_integer_level_and_empty_selection():
    logging.getLogger("device").setLevel(logging.WARNING)
    BaseIntegrationDriver.configure_logging(files=[], default_level=logging.ERROR)
    assert logging.getLogger("__main__").level == logging.ERROR
    assert logging.getLogger("device").level == logging.WARNING


@pytest.mark.parametrize("level", ["DEBIG", "", True])
def test_invalid_levels_fail_without_changing_loggers(level):
    logging.getLogger("device").setLevel(logging.WARNING)
    with pytest.raises(ValueError, match="[Ll]og level"):
        BaseIntegrationDriver.configure_logging(
            files=["device.py"], default_level=level
        )
    assert logging.getLogger("device").level == logging.WARNING


def test_invalid_environment_level_is_not_silently_ignored(monkeypatch):
    monkeypatch.setenv("UC_LOG_LEVEL", "bad")
    with pytest.raises(ValueError, match="Unknown log level"):
        BaseIntegrationDriver.configure_logging(files=[])


def test_package_entrypoint_configures_qualified_module_names(tmp_path, monkeypatch):
    (tmp_path / "device.py").touch()
    (tmp_path / "__init__.py").touch()
    monkeypatch.setattr(
        sys.modules["__main__"], "__file__", str(tmp_path / "__main__.py")
    )
    monkeypatch.setattr(sys.modules["__main__"], "__package__", "my_integration")

    BaseIntegrationDriver.configure_logging()

    assert logging.getLogger("my_integration").level == logging.DEBUG
    assert logging.getLogger("my_integration.device").level == logging.DEBUG


def test_interactive_session_requires_explicit_discovery_location(
    monkeypatch, tmp_path
):
    monkeypatch.delattr(sys.modules["__main__"], "__file__")
    with pytest.raises(ValueError, match="Provide directory or files"):
        BaseIntegrationDriver.configure_logging()
    BaseIntegrationDriver.configure_logging(directory=tmp_path)
    BaseIntegrationDriver.configure_logging(files=["device.py"])
    assert logging.getLogger("device").level == logging.DEBUG


def test_missing_discovery_directory_is_reported(tmp_path):
    with pytest.raises(FileNotFoundError):
        BaseIntegrationDriver.configure_logging(directory=tmp_path / "missing")
