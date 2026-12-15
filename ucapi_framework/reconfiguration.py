"""Results for opt-in runtime device reconfiguration."""

from dataclasses import dataclass


class DeviceReconfigurationError(Exception):
    """Reconfiguration stopped before application; a callback did not commit.

    Commit callbacks must leave saved configuration unchanged when they fail.
    """


@dataclass(frozen=True)
class DeviceReconfigurationResult:
    """Separate successful persistence from runtime application/reconnection.

    committed means the supplied commit callback returned True. With no callback,
    configuration was already saved by the caller, so committed is False.
    failed may include post-commit hook/connection failures; it never implies
    rollback. deferred means absent devices or connection deferred by lifecycle.
    connected lists connections attempted successfully by restart=True, not
    devices that were already connected. Apply-only calls leave it empty.
    """

    committed: bool = False
    applied: tuple[str, ...] = ()
    connected: tuple[str, ...] = ()
    deferred: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
