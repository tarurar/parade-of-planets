"""A terminal backend fake that records what the observatory asks of it."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping

# Events among the keys: the protection stops working while the observatory waits for the next key.
ALTERNATE_SCREEN_LOST = "ALTERNATE_SCREEN_LOST"
HIDDEN_INPUT_LOST = "HIDDEN_INPUT_LOST"
IDLE_POLL = "IDLE_POLL"


def keystrokes(*lines: str) -> list[str]:
    """The keys an observer presses to type each line and then Enter."""
    return [key for line in lines for key in (*line, "ENTER")]


class FakeTerminalBackend:
    """A terminal whose alternate screen and hidden input are confirmed, refused or broken on request.

    ``failures`` maps a request (``enter``, ``hide``, ``restore`` or ``leave``)
    to the exception the terminal raises while serving it.

    ``keys`` are what the observer presses, in order; once they run out the
    terminal reports the end of input. ``ALTERNATE_SCREEN_LOST`` or
    ``HIDDEN_INPUT_LOST`` among them makes that protection stop working
    during the wait for the key after it. ``screen`` collects everything written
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
        size: tuple[int, int] = (80, 24),
    ) -> None:
        self.confirms = confirms
        self.hides_input = hides_input
        self.failures = dict(failures or {})
        self.size = size
        self.requests: list[str] = []
        self.on_alternate_screen = False
        self.input_hidden = False
        self.keys = deque(keys)
        self.screen = ""
        self.visible_screen = ""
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

    def confirm_alternate_screen(self) -> bool:
        return self.on_alternate_screen

    def confirm_hidden_input(self) -> bool:
        return self.input_hidden

    def read_key(self, timeout: float | None = None) -> str | None:
        if not (self.on_alternate_screen and self.input_hidden):
            self.unprotected_reads += 1
        while self.keys and self.keys[0] in (ALTERNATE_SCREEN_LOST, HIDDEN_INPUT_LOST):
            self.lose(self.keys.popleft())
        if self.keys and self.keys[0] == IDLE_POLL:
            self.keys.popleft()
            return None
        return self.keys.popleft() if self.keys else "EOF"

    def write(self, text: str) -> None:
        if self.on_alternate_screen:
            self.screen += text
            self.visible_screen += text
        else:
            self.normal_screen += text

    def clear_screen(self) -> None:
        self.erasures += 1
        self.visible_screen = ""

    def terminal_size(self) -> tuple[int, int]:
        return self.size

    def lose(self, protection: str) -> None:
        """Stop ``ALTERNATE_SCREEN_LOST`` or ``HIDDEN_INPUT_LOST`` from working, as another program might."""
        if protection == ALTERNATE_SCREEN_LOST:
            self.on_alternate_screen = False
        else:
            self.input_hidden = False

    def _fail(self, request: str) -> None:
        if request in self.failures:
            raise self.failures[request]
