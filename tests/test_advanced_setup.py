"""Opt-in intro checkbox, legacy compatibility, and manager backup field contract."""

import json
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from ucapi import (
    AbortDriverSetup,
    DriverSetupRequest,
    IntegrationSetupError,
    RequestUserInput,
    SetupComplete,
    SetupError,
    UserDataResponse,
)

from ucapi_framework import BaseConfigManager, BaseSetupFlow, SetupSteps


@dataclass
class Config:
    identifier: str
    name: str


class SetupFlow(BaseSetupFlow[Config]):
    pre_discovery = False

    def get_manual_entry_form(self):
        return RequestUserInput("Device", [])

    async def query_device(self, input_values):
        return Config("new", "New device")

    async def get_pre_discovery_screen(self):
        return RequestUserInput("Before discovery", []) if self.pre_discovery else None


@pytest.fixture
async def flow(tmp_path):
    config = BaseConfigManager(str(tmp_path), config_class=Config)
    driver = SimpleNamespace(oauth_callbacks=None, _pending_setup_task=None)
    flow = SetupFlow(config, driver=cast(Any, driver))
    flow._await_setup_completion = AsyncMock()
    yield flow


async def start(flow, expert=False, *, reconfigure=False, legacy=False, **extra):
    data = {} if legacy else {"uc.expert": expert}
    return await flow.handle_driver_setup(
        DriverSetupRequest(
            reconfigure=reconfigure, setup_data=cast(dict[str, str], {**data, **extra})
        )
    )


def values(**data):
    return UserDataResponse(input_values=data)


def field(screen, name):
    return next(item for item in screen.settings if item["id"] == name)


def actions(screen, name="uc.action"):
    return {item["id"] for item in field(screen, name)["field"]["dropdown"]["items"]}


def require_form_inputs(screen, inputs):
    """Model core's required-input check before forwarding to the driver.

    A dropdown default does not supply a missing key in an API submission.
    Calling handle_driver_setup directly bypasses this validation layer.
    """
    for setting in screen.settings:
        if "label" not in setting["field"]:
            assert setting["id"] in inputs, f"Missing form input: {setting['id']}"


@pytest.mark.parametrize(
    "expert,expected",
    [
        (False, False),
        ("false", False),
        (True, True),
        ("true", True),
        (" TRUE ", True),
        ("0", False),
    ],
)
async def test_intro_checkbox_selects_normal_or_advanced_entry(flow, expert, expected):
    screen = await start(flow, expert)
    assert flow.advanced_setup is expected
    if expected:
        assert flow._setup_step == SetupSteps.ADVANCED_OPTIONS
        assert actions(screen, "uc.mode") == {"search", "restore"}
        screen = await flow.handle_driver_setup(values(**{"uc.mode": "search"}))
    assert screen.title == "Device"
    assert not any(s["id"] == "restore_from_backup" for s in screen.settings)


async def test_normal_entry_preserves_pre_discovery_routing(flow):
    flow.pre_discovery = True
    screen = await start(flow)
    assert screen.title == "Before discovery"
    screen = await flow.handle_driver_setup(values(setting="value"))
    assert screen.title == "Device"
    assert flow._pre_discovery_data == {"setting": "value"}


async def test_legacy_intro_and_reconfigure_fields_remain_unchanged(flow):
    screen = await start(flow, legacy=True)
    assert field(screen, "restore_from_backup") and not flow.advanced_setup
    screen = await flow.handle_driver_setup(values(restore_from_backup=False))
    assert screen.title == "Device"
    flow.config.add_or_update(Config("saved", "Saved"))
    menu = await start(flow, legacy=True, reconfigure=True)
    assert {"backup", "restore", "update", "remove", "reset"} <= actions(menu, "action")
    backup = await flow.handle_driver_setup(values(action="backup", choice="saved"))
    assert (
        json.loads(field(backup, "backup_data")["field"]["textarea"]["value"])[0][
            "identifier"
        ]
        == "saved"
    )


@pytest.mark.parametrize("configured", [False, True])
async def test_normal_reconfigure_hides_backup_restore_and_preserves_device_actions(
    flow, configured
):
    if configured:
        flow.config.add_or_update(Config("saved", "Saved"))
    menu = await start(flow, reconfigure=True)
    assert not {"backup", "restore"} & actions(menu)
    assert "add" in actions(menu)
    if configured:
        assert {"update", "remove", "reset"} <= actions(menu)
    result = await flow.handle_driver_setup(values(**{"uc.action": "backup"}))
    assert isinstance(result, SetupError)


async def test_manager_backup_and_restore_contract(flow):
    flow.config.add_or_update(Config("saved", "Saved"))
    original = flow.config.snapshot()
    # Manager detects uc.expert in driver.json, starts advanced reconfiguration,
    # selects uc.action=backup and reads uc.config before aborting the session.
    menu = await start(flow, "true", reconfigure=True)
    assert {"backup", "restore"} <= actions(menu)
    require_form_inputs(menu, {"uc.action": "backup"})
    backup = await flow.handle_driver_setup(values(**{"uc.action": "backup"}))
    data = field(backup, "uc.config")["field"]["textarea"]["value"]
    assert json.loads(data) == [{"identifier": "saved", "name": "Saved"}]
    await flow.handle_driver_setup(AbortDriverSetup(error=IntegrationSetupError.OTHER))
    assert flow.config.snapshot() == original
    # Restore through the same generic setup form contract (no device choice).
    menu = await start(flow, "true", reconfigure=True)
    require_form_inputs(menu, {"uc.action": "restore"})
    restore = await flow.handle_driver_setup(values(**{"uc.action": "restore"}))
    assert field(restore, "uc.config")
    retry = await flow.handle_driver_setup(values(**{"uc.config": "invalid"}))
    assert isinstance(retry, RequestUserInput)
    assert flow.config.snapshot() == original
    restored = [{"identifier": "replacement", "name": "Restored"}]
    complete = await flow.handle_driver_setup(
        values(**{"uc.config": json.dumps(restored)})
    )
    assert isinstance(complete, SetupComplete)
    assert flow.config.snapshot() == [Config("replacement", "Restored")]


async def test_initial_advanced_restore_and_retry(flow):
    await start(flow, True)
    restore = await flow.handle_driver_setup(values(**{"uc.mode": "restore"}))
    assert field(restore, "uc.config")
    retry = await flow.handle_driver_setup(values(**{"uc.config": ""}))
    assert isinstance(retry, RequestUserInput) and field(retry, "uc.config")
    result = await flow.handle_driver_setup(
        values(**{"uc.config": '[{"identifier":"restored","name":"Restored"}]'})
    )
    assert isinstance(result, SetupComplete)
    assert flow.config.get("restored") == Config("restored", "Restored")


@pytest.mark.parametrize("expert", [False, True])
async def test_reset_respects_intro_choice(flow, expert):
    flow.config.add_or_update(Config("saved", "Saved"))
    await start(flow, expert, reconfigure=True)
    screen = await flow.handle_driver_setup(values(**{"uc.action": "reset"}))
    assert not flow.config.snapshot()  # Existing reset-clears-config behavior.
    assert flow._setup_step == (
        SetupSteps.ADVANCED_OPTIONS if expert else SetupSteps.MANUAL_ENTRY
    )
    if not expert:
        assert screen.title == "Device"


async def test_advanced_choice_is_reset_for_next_setup_request(flow):
    await start(flow, True, reconfigure=True)
    await flow.handle_driver_setup(AbortDriverSetup(error=IntegrationSetupError.OTHER))
    menu = await start(flow, False, reconfigure=True)
    assert not flow.advanced_setup and "restore" not in actions(menu)
    legacy = await start(flow, legacy=True, reconfigure=True)
    assert "restore" in actions(legacy, "action")


@pytest.mark.parametrize(
    "reconfigure,expert", [(False, False), (False, True), (True, False), (True, True)]
)
async def test_migration_notices_survive_new_entry(flow, reconfigure, expert):
    flow.is_migration_required = AsyncMock(return_value=True)
    screen = await start(
        flow, expert, reconfigure=reconfigure, previous_version="1.0.0"
    )
    assert field(screen, "migration_required")["field"]["label"]["value"] == "1.0.0"
    assert field(screen, "migration_notice")
    flow.is_migration_required.assert_awaited_once_with("1.0.0")


async def test_migration_possible_and_stale_version_are_not_lost(flow):
    class MigratingFlow(SetupFlow):
        async def get_migration_data(self, previous_version, current_version):
            raise NotImplementedError

    flow = MigratingFlow(flow.config, driver=flow.driver)
    flow.is_migration_required = AsyncMock(return_value=True)
    await start(flow, previous_version="1.0.0")
    screen = await start(flow)
    assert field(screen, "migration_possible")
    assert not any(s["id"] == "migration_required" for s in screen.settings)


@pytest.mark.parametrize("reconfigure", [False, True])
async def test_custom_actions_extend_both_menus_without_mutating_options(
    flow, reconfigure
):
    option = {
        "id": "integration.test",
        "label": "Test connection",
        "advanced_only": True,
    }
    flow.get_additional_setup_actions = AsyncMock(return_value=[option])
    screen = await start(flow, True, reconfigure=reconfigure)
    name = "uc.action" if reconfigure else "uc.mode"
    assert "integration.test" in actions(screen, name)
    shown = next(
        i
        for i in field(screen, name)["field"]["dropdown"]["items"]
        if i["id"] == "integration.test"
    )
    assert shown == {"id": "integration.test", "label": {"en": "Test connection"}}
    assert option["advanced_only"] is True and option["label"] == "Test connection"
    flow.get_additional_setup_actions.assert_awaited_once_with(reconfigure=reconfigure)
    builtins = {"add", "restore"} if reconfigure else {"search", "restore"}
    assert builtins <= actions(screen, name)


@pytest.mark.parametrize("legacy", [False, True])
async def test_hidden_custom_actions_cannot_be_selected_in_normal_menu(flow, legacy):
    flow.get_additional_setup_actions = AsyncMock(
        return_value=[
            {"id": "visible", "label": {"en": "Visible"}},
            {"id": "hidden", "label": {"en": "Hidden"}, "advanced_only": True},
        ]
    )
    flow.handle_setup_action = AsyncMock(return_value=SetupComplete())
    screen = await start(flow, False, legacy=legacy, reconfigure=True)
    name = "action" if legacy else "uc.action"
    assert "visible" in actions(screen, name) and "hidden" not in actions(screen, name)
    assert isinstance(
        await flow.handle_driver_setup(values(**{name: "hidden"})), SetupError
    )
    flow.handle_setup_action.assert_not_awaited()


@pytest.mark.parametrize("reconfigure", [False, True])
async def test_custom_action_followup_forms_keep_action_and_context(flow, reconfigure):
    flow.get_additional_setup_actions = AsyncMock(
        return_value=[{"id": "custom", "label": "Custom"}]
    )
    flow.handle_setup_action = AsyncMock(
        side_effect=[RequestUserInput("Custom form", []), None]
    )
    await start(flow, True, reconfigure=reconfigure)
    first = values(**{"uc.action" if reconfigure else "uc.mode": "custom"})
    screen = await flow.handle_driver_setup(first)
    assert (
        screen.title == "Custom form" and flow._setup_step == SetupSteps.CUSTOM_ACTION
    )
    answer = values(answer="provided")
    resumed = await flow.handle_driver_setup(answer)
    calls = flow.handle_setup_action.await_args_list
    assert len(calls) == 2
    assert calls[0].args == ("custom", first) and calls[1].args == ("custom", answer)
    assert all(call.kwargs == {"reconfigure": reconfigure} for call in calls)
    assert resumed.title == ({"en": "Configuration mode"} if reconfigure else "Device")
    assert flow._custom_setup_action is None
    assert not flow.config.snapshot()  # Returning None never silently saves a config.


@pytest.mark.parametrize(
    "option",
    [
        {"id": "backup", "label": "Override backup"},
        {"id": "search", "label": "Override setup"},
        {"id": "custom", "label": "Bad flag", "advanced_only": "true"},
        {"id": "custom", "label": {}},
        {"id": "", "label": "No ID"},
    ],
)
async def test_invalid_custom_actions_are_rejected(flow, option):
    flow.get_additional_setup_actions = AsyncMock(return_value=[option])
    with pytest.raises(ValueError):
        await start(flow, True)


async def test_duplicate_custom_ids_are_rejected_even_if_one_is_hidden(flow):
    flow.get_additional_setup_actions = AsyncMock(
        return_value=[
            {"id": "custom", "label": "First"},
            {"id": "custom", "label": "Second", "advanced_only": True},
        ]
    )
    with pytest.raises(ValueError, match="unique"):
        await start(flow, False, reconfigure=True)


async def test_framework_actions_never_dispatch_to_custom_handler(flow):
    flow.get_additional_setup_actions = AsyncMock(
        return_value=[{"id": "custom", "label": "Custom"}]
    )
    flow.handle_setup_action = AsyncMock()
    await start(flow, True)
    screen = await flow.handle_driver_setup(values(**{"uc.mode": "restore"}))
    assert field(screen, "uc.config")
    flow.handle_setup_action.assert_not_awaited()


@pytest.mark.parametrize("outcome", ["complete", "error", "exception", "invalid"])
async def test_custom_action_terminal_results_and_errors(flow, outcome, caplog):
    flow.get_additional_setup_actions = AsyncMock(
        return_value=[{"id": "custom", "label": "Custom"}]
    )
    handler = flow.handle_setup_action = AsyncMock()
    if outcome == "exception":
        handler.side_effect = ValueError("private-provider-token")
    else:
        handler.return_value = {
            "complete": SetupComplete(),
            "error": SetupError(),
            "invalid": Config("bad", "Not a setup action"),
        }[outcome]
    await start(flow, True)
    result = await flow.handle_driver_setup(values(**{"uc.mode": "custom"}))
    assert isinstance(result, SetupComplete if outcome == "complete" else SetupError)
    assert flow._custom_setup_action is None and not flow.config.snapshot()
    assert "private-provider-token" not in caplog.text


async def test_abort_and_new_request_discard_custom_conversation(flow):
    flow.get_additional_setup_actions = AsyncMock(
        return_value=[{"id": "custom", "label": "Custom"}]
    )
    flow.handle_setup_action = AsyncMock(
        return_value=RequestUserInput("Custom form", [])
    )
    await start(flow, True)
    await flow.handle_driver_setup(values(**{"uc.mode": "custom"}))
    await flow.handle_driver_setup(AbortDriverSetup(error=IntegrationSetupError.OTHER))
    assert flow._custom_setup_action is None
    await start(flow, False, reconfigure=True)
    assert flow._custom_setup_action is None
    flow.handle_setup_action.assert_awaited_once()


@pytest.mark.parametrize("action", ["update", "remove"])
async def test_sdk_device_actions_ask_for_device_after_action_selection(flow, action):
    flow.config.add_or_update(Config("first", "First"))
    flow.config.add_or_update(Config("second", "Second"))
    menu = await start(flow, True, reconfigure=True)
    require_form_inputs(menu, {"uc.action": action})
    page = await flow.handle_driver_setup(values(**{"uc.action": action}))
    assert flow._setup_step == SetupSteps.CONFIGURATION_DEVICE
    require_form_inputs(page, {"uc.device": "second"})
    assert actions(page, "uc.device") == {"first", "second"}
    assert len(flow.config.snapshot()) == 2
    retry = await flow.handle_driver_setup(values(**{"uc.device": "missing"}))
    assert field(retry, "uc.device") and len(flow.config.snapshot()) == 2
    result = await flow.handle_driver_setup(values(**{"uc.device": "second"}))
    if action == "update":
        assert result.title == "Device" and flow.selected_config_id == "second"
    else:
        assert isinstance(result, SetupComplete)
        assert flow.config.snapshot() == [Config("first", "First")]


async def test_sdk_device_selection_is_cleared_on_abort_and_new_request(flow):
    flow.config.add_or_update(Config("saved", "Saved"))
    await start(flow, True, reconfigure=True)
    await flow.handle_driver_setup(values(**{"uc.action": "remove"}))
    await flow.handle_driver_setup(AbortDriverSetup(error=IntegrationSetupError.OTHER))
    assert flow._configuration_device_action is None
    menu = await start(flow, True, reconfigure=True)
    require_form_inputs(menu, {"uc.action": "backup"})
    assert flow.config.contains("saved")


async def test_sdk_restore_without_saved_devices_does_not_require_device_choice(flow):
    menu = await start(flow, True, reconfigure=True)
    require_form_inputs(menu, {"uc.action": "restore"})
    page = await flow.handle_driver_setup(values(**{"uc.action": "restore"}))
    require_form_inputs(page, {"uc.config": "[]"})
    assert field(page, "uc.config")
