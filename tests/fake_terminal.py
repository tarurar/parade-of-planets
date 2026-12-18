"""A terminal backend fake that records what the observatory asks of it."""

from __future__ import annotations


class FakeTerminalBackend:
    """A terminal whose alternate screen is confirmed, refused or broken on request."""

    def __init__(self, *, confirms: bool = True, failure: BaseException | None = None) -> None:
        self.confirms = confirms
        self.failure = failure
        self.requests: list[str] = []
        self.on_alternate_screen = False

    def enter_alternate_screen(self) -> bool:
        self.requests.append("enter")
        if self.failure is not None:
            raise self.failure
        self.on_alternate_screen = self.confirms
        return self.confirms

    def leave_alternate_screen(self) -> None:
        self.requests.append("leave")
        self.on_alternate_screen = False
