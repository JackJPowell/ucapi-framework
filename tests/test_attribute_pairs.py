"""Regression tests for attribute payloads using the real ucapi store."""

import asyncio
from unittest.mock import MagicMock

import pytest
from ucapi import Entities

from ucapi_framework import MediaPlayerAttributes, MediaPlayerEntity, SensorEntity


async def make_entity(cls, attributes):
    kwargs = {"attributes": dict(attributes)}
    if cls.__name__ == "ButtonEntity":
        kwargs = {}
    elif cls.__name__ != "SelectEntity":
        kwargs["features"] = []
    entity = cls("test.entity", "Test", **kwargs)
    api = MagicMock()
    api.configured_entities = Entities("configured", asyncio.get_running_loop())
    api.configured_entities.add(entity)
    api.configured_entities.update_attributes = MagicMock(
        wraps=api.configured_entities.update_attributes
    )
    entity._api = api
    return entity, api.configured_entities.update_attributes


@pytest.mark.parametrize("force", [False, True])
async def test_sensor_unit_change_keeps_unchanged_zero_value(force):
    entity, publish = await make_entity(SensorEntity, {"value": 0, "unit": "s"})
    update = {"unit": "min"}
    entity.update(update, force=force)
    publish.assert_called_once_with(entity.id, {"value": 0, "unit": "min"})
    assert update == {"unit": "min"}


async def test_sensor_supplied_value_wins_over_cached_value():
    entity, publish = await make_entity(SensorEntity, {"value": 20, "unit": "°C"})
    entity.update({"value": 68, "unit": "°F"})
    publish.assert_called_once_with(entity.id, {"value": 68, "unit": "°F"})


async def test_sensor_without_value_does_not_invent_one():
    entity, publish = await make_entity(SensorEntity, {"unit": "s"})
    entity.update({"unit": "min"})
    publish.assert_called_once_with(entity.id, {"unit": "min"})


async def test_unchanged_sensor_update_does_not_publish():
    entity, publish = await make_entity(SensorEntity, {"value": 0, "unit": "s"})
    entity.update({"value": 0, "unit": "s"})
    publish.assert_not_called()


async def test_new_media_timestamp_keeps_unchanged_position():
    entity, publish = await make_entity(
        MediaPlayerEntity,
        {"media_position": 0, "media_position_updated_at": "2026-12-18T10:00:00Z"},
    )
    entity.update(
        MediaPlayerAttributes(
            MEDIA_POSITION=0, MEDIA_POSITION_UPDATED_AT="2026-12-18T10:00:05Z"
        )
    )
    publish.assert_called_once_with(
        entity.id,
        {"media_position": 0, "media_position_updated_at": "2026-12-18T10:00:05Z"},
    )


async def test_position_change_keeps_timestamp_supplied_with_reading():
    entity, publish = await make_entity(
        MediaPlayerEntity,
        {"media_position": 0, "media_position_updated_at": "2026-12-18T10:00:00Z"},
    )
    entity.update(
        {"media_position": 10, "media_position_updated_at": "2026-12-18T10:00:00Z"}
    )
    publish.assert_called_once_with(
        entity.id,
        {"media_position": 10, "media_position_updated_at": "2026-12-18T10:00:00Z"},
    )


async def test_timestamp_only_update_uses_cached_position():
    entity, publish = await make_entity(
        MediaPlayerEntity,
        {"media_position": 0, "media_position_updated_at": "2026-12-18T10:00:00Z"},
    )
    entity.update({"media_position_updated_at": "2026-12-18T10:00:05Z"})
    publish.assert_called_once_with(
        entity.id,
        {"media_position": 0, "media_position_updated_at": "2026-12-18T10:00:05Z"},
    )


async def test_new_position_without_timestamp_does_not_reuse_old_time():
    entity, publish = await make_entity(
        MediaPlayerEntity,
        {"media_position": 0, "media_position_updated_at": "2026-12-18T10:00:00Z"},
    )
    entity.update({"media_position": 10})
    publish.assert_called_once_with(entity.id, {"media_position": 10})


async def test_unrelated_media_update_does_not_republish_position():
    entity, publish = await make_entity(
        MediaPlayerEntity,
        {"media_position": 0, "media_position_updated_at": "2026-12-18T10:00:00Z"},
    )
    entity.update({"volume": 50})
    publish.assert_called_once_with(entity.id, {"volume": 50})


@pytest.mark.parametrize(
    ("class_name", "setter", "attribute", "value"),
    [
        ("ButtonEntity", "set_state", "state", "UNAVAILABLE"),
        ("ClimateEntity", "set_target_temperature", "target_temperature", 22.5),
        ("CoverEntity", "set_position", "position", 50),
        ("IREmitterEntity", "set_state", "state", "ON"),
        ("LightEntity", "set_brightness", "brightness", 50),
        ("MediaPlayerEntity", "set_volume", "volume", 50),
        ("NumberEntity", "set_value", "value", 50),
        ("RemoteEntity", "set_state", "state", "ON"),
        ("SelectEntity", "set_current_option", "current_option", "HDMI"),
        ("SensorEntity", "set_value", "value", 50),
        ("SwitchEntity", "set_state", "state", "ON"),
        ("VoiceAssistantEntity", "set_state", "state", "IDLE"),
    ],
)
async def test_setters_publish_before_mutating_shared_store(
    class_name, setter, attribute, value
):
    import ucapi_framework

    cls = getattr(ucapi_framework, class_name)
    entity, publish = await make_entity(cls, {})
    getattr(entity, setter)(value, update=True)
    publish.assert_called_once_with(entity.id, {attribute: value})
    assert entity.attributes[attribute] == value
    publish.reset_mock()
    getattr(entity, setter)(value, update=True)
    publish.assert_not_called()


@pytest.mark.parametrize("cls", [MediaPlayerEntity, SensorEntity])
async def test_bulk_setter_publishes_complete_pair(cls):
    if cls is MediaPlayerEntity:
        before = {
            "media_position": 0,
            "media_position_updated_at": "2026-12-18T10:00:00Z",
        }
        update = {
            "media_position": 0,
            "media_position_updated_at": "2026-12-18T10:00:05Z",
        }
    else:
        before = {"value": 0, "unit": "s"}
        update = {"value": 0, "unit": "min"}
    entity, publish = await make_entity(cls, before)
    entity.set_attributes(**update, update=True)
    publish.assert_called_once_with(entity.id, update)
    assert all(entity.attributes[key] == value for key, value in update.items())


async def test_setter_without_publish_still_updates_local_state():
    entity, publish = await make_entity(MediaPlayerEntity, {"volume": 10})
    entity.set_volume(50)
    assert entity.volume == 50
    publish.assert_not_called()
