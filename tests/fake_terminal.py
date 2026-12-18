"""A terminal backend fake that records what the observatory asks of it."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping


def keystrokes(*lines: str) -> list[str]:
    """The keys an observer presses to type each line and then Enter."""
    return [key for line in lines for key in (*line, "ENTER")]


class FakeTerminalBackend:
    """A terminal whose alternate screen and hidden input are confirmed, refused or broken on request.

    ``failures`` maps a request (``enter``, ``hide``, ``restore`` or ``leave``)
    to the exception the terminal raises while serving it.

    ``keys`` are what the observer presses, in order; once they run out the
    terminal reports the end of input. ``screen`` collects everything written
    while the alternate screen is shown, erased or not, and ``normal_screen``
    everything written while it is not.
    """

    def __init__(
        self,
        *,
        confirms: bool = True,
        hides_input: bool = True,
        failures: Mapping[str, BaseException] | None = None,
        keys: Iterable[str] = (),
    ) -> None:
        self.confirms = confirms
        self.hides_input = hides_input
        self.failures = dict(failures or {})
        self.requests: list[str] = []
        self.on_alternate_screen = False
        self.input_hidden = False
        self.keys = deque(keys)
        self.screen = ""
        self.normal_screen = ""
        self.erasures = 0
        self.unprotected_reads = 0

    def enter_alternate_screen(self) -> bool:
        self.requests.append("enter")
        self.on_alternate_screen = self.confirms
        self._fail("enter")
        return self.confirms

    def enable_hidden_input(self) -> bool:
        self.requests.append("hide")
        self.input_hidden = self.hides_input
        self._fail("hide")
        return self.hides_input

    def restore_input(self) -> None:
        self.requests.append("restore")
        self._fail("restore")
        self.input_hidden = False

    def leave_alternate_screen(self) -> None:
        self.requests.append("leave")
        self._fail("leave")
        self.on_alternate_screen = False

    def read_key(self) -> str:
        if not (self.on_alternate_screen and self.input_hidden):
            self.unprotected_reads += 1
        return self.keys.popleft() if self.keys else "EOF"

    def write(self, text: str) -> None:
        if self.on_alternate_screen:
            self.screen += text
        else:
            self.normal_screen += text

    def clear_screen(self) -> None:
        self.erasures += 1

    def terminal_size(self) -> tuple[int, int]:
        return 80, 24

    def _fail(self, request: str) -> None:
        if request in self.failures:
            raise self.failures[request]
