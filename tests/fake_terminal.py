"""A terminal backend fake that records what the observatory asks of it."""

from __future__ import annotations

from collections.abc import Mapping


class FakeTerminalBackend:
    """A terminal whose alternate screen and hidden input are confirmed, refused or broken on request.

    ``failures`` maps a request (``enter``, ``hide``, ``restore`` or ``leave``)
    to the exception the terminal raises while serving it.
    """

    def __init__(
        self,
        *,
        confirms: bool = True,
        hides_input: bool = True,
        failures: Mapping[str, BaseException] | None = None,
    ) -> None:
        self.confirms = confirms
        self.hides_input = hides_input
        self.failures = dict(failures or {})
        self.requests: list[str] = []
        self.on_alternate_screen = False
        self.input_hidden = False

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

    def _fail(self, request: str) -> None:
        if request in self.failures:
            raise self.failures[request]
