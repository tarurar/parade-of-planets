"""A terminal driver that will not hide what the observer types.

``FaultyTermios`` stands in for the ``termios`` calls while it is active.
Until ``armed`` reports True it passes every call through, so a test can
let the alternate screen confirm normally and then break hidden input.
"""

from __future__ import annotations

import errno
from collections.abc import Callable
from typing import Any, Literal

from tests.pty_harness import termios

Fault = Literal["refused", "ignored", "unreadable", "unconfirmed"]

_LFLAG = 3


def _always() -> bool:
    return True


class FaultyTermios:
    """Terminal settings that keep ``flag`` on once armed.

    ``refused``: a request to turn ``flag`` off fails.
    ``ignored``: a request to turn ``flag`` off succeeds, but ``flag`` stays as it was.
    ``unreadable``: the settings cannot be read.
    ``unconfirmed``: the settings cannot be read while echo is off.
    """

    def __init__(self, fault: Fault, *, flag: int | None = None, armed: Callable[[], bool] = _always) -> None:
        self.fault = fault
        self.flag = termios.ECHO if flag is None else flag
        self._armed = armed
        self._tcgetattr = termios.tcgetattr
        self._tcsetattr = termios.tcsetattr

    def __enter__(self) -> FaultyTermios:
        termios.tcgetattr = self.tcgetattr
        termios.tcsetattr = self.tcsetattr
        return self

    def __exit__(self, *exc_info: object) -> None:
        termios.tcgetattr = self._tcgetattr
        termios.tcsetattr = self._tcsetattr

    def tcgetattr(self, fd: int) -> list[Any]:
        settings = self._tcgetattr(fd)
        if self._armed() and self._hides_state(settings):
            raise termios.error(errno.EIO, "Input/output error")
        return settings

    def tcsetattr(self, fd: int, when: int, settings: list[Any]) -> None:
        if self._armed() and not settings[_LFLAG] & self.flag:
            if self.fault == "refused":
                raise termios.error(errno.EIO, "Input/output error")
            if self.fault == "ignored":
                settings = [*settings]
                settings[_LFLAG] |= self._tcgetattr(fd)[_LFLAG] & self.flag
        self._tcsetattr(fd, when, settings)

    def _hides_state(self, settings: list[Any]) -> bool:
        echo_off = not settings[_LFLAG] & termios.ECHO
        return self.fault == "unreadable" or (self.fault == "unconfirmed" and echo_off)
