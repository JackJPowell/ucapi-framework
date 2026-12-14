"""Atomic persistence and opt-in transactional configuration updates."""

import json
import errno
import os
import stat
from dataclasses import dataclass, field, replace
from unittest.mock import Mock

import pytest

from ucapi_framework import BaseConfigManager


@dataclass
class Entry:
    identifier: str
    name: str
    credentials: dict = field(default_factory=dict)


@pytest.fixture
def manager(tmp_path):
    manager = BaseConfigManager(str(tmp_path), config_class=Entry)
    manager.add_or_update(
        Entry("a", "Account A", {"token": "old-a", "scopes": ["read"]})
    )
    manager.add_or_update(Entry("b", "Account B", {"token": "old-b"}))
    return manager


def disk(manager):
    with open(manager._cfg_file_path, encoding="utf-8") as stream:
        return stream.read()


def replacements(manager):
    entries = manager.snapshot()
    for entry in entries:
        entry.credentials["token"] = "new-" + entry.identifier
    return entries


def test_snapshot_isolates_nested_credentials(manager):
    entries = manager.snapshot()
    entries[0].credentials["scopes"].append("write")
    entries[0].name = "Changed"
    original = next(manager.all())
    assert original.name == "Account A"
    assert original.credentials["scopes"] == ["read"]


def test_commit_batch_publishes_only_after_file_replacement(manager, monkeypatch):
    before, original = disk(manager), list(manager.all())
    candidate = replacements(manager)
    original_replace = os.replace

    def commit(source, target):
        assert disk(manager) == before
        assert list(manager.all()) == original
        with open(source, encoding="utf-8") as stream:
            staged = json.load(stream)
        assert [entry["credentials"]["token"] for entry in staged] == ["new-a", "new-b"]
        assert os.path.dirname(source) == os.path.dirname(target)
        original_replace(source, target)

    monkeypatch.setattr("ucapi_framework.config.os.replace", commit)
    assert manager.commit_updates(candidate)
    assert [entry.credentials["token"] for entry in manager.all()] == ["new-a", "new-b"]
    assert all(
        entry is not previous for entry, previous in zip(manager.all(), original)
    )
    candidate[0].credentials["token"] = "mutated-after-save"
    assert next(manager.all()).credentials["token"] == "new-a"
    reloaded = BaseConfigManager(manager.data_path, config_class=Entry)
    assert list(reloaded.all()) == list(manager.all())


@pytest.mark.parametrize(
    "failure", ["serialize", "open", "write", "flush", "sync", "replace", "permissions"]
)
def test_transaction_failure_preserves_disk_and_live_objects(
    manager, tmp_path, monkeypatch, failure
):
    before, original = disk(manager), list(manager.all())
    candidate = replacements(manager)
    if failure == "serialize":
        candidate[1].credentials["invalid"] = object()
    elif failure in ("write", "flush"):
        real_open = open

        class FailingStream:
            def __init__(self, stream):
                self.stream = stream

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.stream.close()

            def fileno(self):
                return self.stream.fileno()

            def write(self, payload):
                self.stream.write(payload[:20])
                if failure == "write":
                    raise OSError("disk full")
                return self.stream.write(payload[20:])

            def flush(self):
                raise OSError("flush failed")

        def failing_open(file, *args, **kwargs):
            stream = real_open(file, *args, **kwargs)
            return FailingStream(stream) if isinstance(file, int) else stream

        monkeypatch.setattr("builtins.open", failing_open)
    else:
        operation = {
            "open": "open",
            "sync": "fsync",
            "replace": "replace",
            "permissions": "fchmod",
        }[failure]
        monkeypatch.setattr(
            f"ucapi_framework.config.os.{operation}",
            Mock(side_effect=OSError("write failed")),
        )
    assert not manager.commit_updates(candidate)
    assert disk(manager) == before
    assert all(entry is previous for entry, previous in zip(manager.all(), original))
    assert [entry.credentials["token"] for entry in manager.all()] == ["old-a", "old-b"]
    assert not list(tmp_path.glob(".config.json.*.tmp"))


def test_success_preserves_unaffected_object_identity_and_existing_callbacks(manager):
    before = list(manager.all())
    manager._add_handler, manager._remove_handler = Mock(), Mock()
    update = replacements(manager)[0]
    assert manager.commit_updates([update])
    after = list(manager.all())
    assert after[0] is not before[0] and after[1] is before[1]
    manager._add_handler.assert_not_called()
    manager._remove_handler.assert_not_called()


@pytest.mark.parametrize("invalid", ["unknown", "duplicate", "ambiguous_existing"])
def test_invalid_transaction_never_writes(manager, monkeypatch, invalid):
    candidate = replacements(manager)
    if invalid == "unknown":
        candidate[0].identifier = "missing"
    elif invalid == "duplicate":
        candidate.append(candidate[0])
    else:
        manager._config.append(manager._config[0])
    writer = Mock()
    monkeypatch.setattr(manager, "_store_snapshot", writer)
    assert not manager.commit_updates(candidate)
    writer.assert_not_called()


def test_empty_commit_is_noop(manager, monkeypatch):
    writer = Mock()
    monkeypatch.setattr(manager, "_store_snapshot", writer)
    assert manager.commit_updates([])
    writer.assert_not_called()


def test_update_hook_is_applied_to_staged_objects_only(tmp_path):
    class CustomManager(BaseConfigManager[Entry]):
        def update_device_fields(self, existing, updated):
            existing.credentials["token"] = updated.credentials["token"]

    manager = CustomManager(str(tmp_path), config_class=Entry)
    original = Entry("a", "Original", {"token": "old"})
    manager.add_or_update(original)
    assert manager.commit_updates([Entry("a", "Ignored", {"token": "new"})])
    saved = next(manager.all())
    assert saved.name == "Original" and saved.credentials["token"] == "new"
    assert original.credentials["token"] == "old"


def test_failed_update_hook_does_not_mutate_live_config(tmp_path):
    class CustomManager(BaseConfigManager[Entry]):
        def update_device_fields(self, existing, updated):
            existing.credentials["token"] = "partially-mutated"
            raise ValueError("secret-provider-credential")

    manager = CustomManager(str(tmp_path), config_class=Entry)
    manager.add_or_update(Entry("a", "Original", {"token": "old"}))
    before = disk(manager)
    assert not manager.commit_updates([Entry("a", "New")])
    assert disk(manager) == before
    assert next(manager.all()).credentials["token"] == "old"


def test_custom_store_is_not_silently_bypassed(tmp_path):
    class CustomStore(BaseConfigManager[Entry]):
        def store(self):
            return True

    manager = CustomStore(str(tmp_path), config_class=Entry)
    manager.add_or_update(Entry("a", "Original"))
    with pytest.raises(NotImplementedError, match="Custom store"):
        manager.commit_updates([Entry("a", "Changed")])
    assert next(manager.all()).name == "Original"
    assert not (tmp_path / "config.json").exists()


def test_custom_atomic_storage_hook_is_shared_by_store_and_commit(tmp_path):
    class CustomStore(BaseConfigManager[Entry]):
        def store(self):
            return self._store_snapshot(self._config)

        def _store_snapshot(self, devices):
            self.persisted = json.dumps([entry.name for entry in devices])
            return True

    manager = CustomStore(str(tmp_path), config_class=Entry)
    manager.add_or_update(Entry("a", "Original"))
    assert manager.commit_updates([Entry("a", "Changed")])
    assert manager.persisted == '["Changed"]'
    assert next(manager.all()).name == "Changed"


def test_legacy_failed_update_does_not_append_duplicate_or_notify(manager, monkeypatch):
    original, before = next(manager.all()), disk(manager)
    manager._add_handler = Mock()
    store = Mock(return_value=False)
    monkeypatch.setattr(manager, "store", store)
    assert manager.add_or_update(replace(original, name="Changed")) is None
    assert len(list(manager.all())) == 2
    assert next(manager.all()) is original and original.name == "Changed"
    assert disk(manager) == before
    store.assert_called_once()
    manager._add_handler.assert_not_called()


def test_legacy_update_retains_object_identity(manager):
    original = next(manager.all())
    assert manager.update(replace(original, name="Changed"))
    assert next(manager.all()) is original and original.name == "Changed"


def test_atomic_store_preserves_mode_and_ownership(manager):
    os.chmod(manager._cfg_file_path, 0o640)
    before = os.stat(manager._cfg_file_path)
    assert manager.store()
    after = os.stat(manager._cfg_file_path)
    assert stat.S_IMODE(after.st_mode) == 0o640
    assert (after.st_uid, after.st_gid) == (before.st_uid, before.st_gid)


def test_atomic_store_follows_symlink_without_replacing_link(manager, tmp_path):
    target = tmp_path / "actual.json"
    os.rename(manager._cfg_file_path, target)
    os.symlink("actual.json", manager._cfg_file_path)
    assert manager.commit_updates(replacements(manager))
    assert os.path.islink(manager._cfg_file_path)
    assert json.loads(target.read_text())[0]["credentials"]["token"] == "new-a"


def test_directory_sync_failure_does_not_report_committed_data_as_failed(
    manager, monkeypatch
):
    fsync = os.fsync

    def fail_directory(descriptor):
        if stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise OSError("directory sync unsupported")
        fsync(descriptor)

    monkeypatch.setattr("ucapi_framework.config.os.fsync", fail_directory)
    assert manager.commit_updates(replacements(manager))
    assert next(manager.all()).credentials["token"] == "new-a"
    assert json.loads(disk(manager))[0]["credentials"]["token"] == "new-a"


def test_store_serialization_failure_preserves_file(manager):
    before = disk(manager)
    next(manager.all()).credentials["invalid"] = object()
    with pytest.raises(TypeError):
        manager.store()
    assert disk(manager) == before


def test_temporary_name_collision_never_removes_existing_file(
    manager, tmp_path, monkeypatch
):
    monkeypatch.setattr(
        "ucapi_framework.config.secrets.token_hex", lambda _: "collision"
    )
    collision = tmp_path / ".config.json.collision.tmp"
    collision.write_text("other writer's data")
    before = disk(manager)
    assert not manager.store()
    assert collision.read_text() == "other writer's data"
    assert disk(manager) == before


@pytest.mark.parametrize("restriction", ["file_mount", "directory_permissions"])
def test_legacy_filesystem_fallback_is_never_used_for_transactions(
    manager, tmp_path, monkeypatch, restriction
):
    if restriction == "file_mount":
        monkeypatch.setattr(
            "ucapi_framework.config.os.replace",
            Mock(side_effect=OSError(errno.EBUSY, "mount point")),
        )
    else:
        real_open = os.open

        def locked_directory(path, flags, *args):
            if flags & os.O_CREAT:
                raise PermissionError(errno.EACCES, "directory is not writable")
            return real_open(path, flags, *args)

        monkeypatch.setattr("ucapi_framework.config.os.open", locked_directory)
    before = disk(manager)
    assert not manager.commit_updates(replacements(manager))
    assert disk(manager) == before
    assert next(manager.all()).credentials["token"] == "old-a"
    assert manager.update(replace(next(manager.all()), name="Legacy update"))
    assert json.loads(disk(manager))[0]["name"] == "Legacy update"
    assert not list(tmp_path.glob(".config.json.*.tmp"))
