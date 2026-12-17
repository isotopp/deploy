"""End a command in good order on Ctrl-C, SIGTERM or a lost connection."""

from __future__ import annotations

import signal
import sys
import threading
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from types import FrameType
from typing import Any

from .output import say

SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


class Interruption(KeyboardInterrupt):
    """Raised for a signal, so that a command can clean up first."""

    def __init__(self, number: int) -> None:
        name = "Ctrl-C" if number == signal.SIGINT else signal.Signals(number).name
        super().__init__(f"stopped by {name}")
        self.number = number
        self.explained = False

    def explain(self, lines: Sequence[str]) -> None:
        """Say what is true now, instead of the general words about a failed command."""
        for line in lines:
            self.add_note(line)
        self.explained = True


class SignalGuard:
    """Turn signals into exceptions, but hold them back while Apache restarts."""

    def __init__(self) -> None:
        self._handlers: dict[int, Any] = {}
        self._holding = False
        self._held: int | None = None

    def install(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            return  # Python allows handlers only there.
        for number in SIGNALS:
            # Somebody who runs deploy with nohup wants it to ignore SIGHUP.
            if signal.getsignal(number) not in (signal.SIG_IGN, None):
                self._handlers[number] = signal.signal(number, self._handle)

    def uninstall(self) -> None:
        for number, handler in self._handlers.items():
            signal.signal(number, handler)
        self._handlers.clear()

    def _handle(self, number: int, frame: FrameType | None) -> None:
        if not self._holding:
            raise Interruption(number)
        if self._held is None:
            say("deploy puts Apache in order first, then it stops", sys.stderr)
        self._held = number

    @contextmanager
    def hold(self) -> Generator[None]:
        outer, self._holding = self._holding, True
        try:
            yield
        finally:
            self._holding = outer

    def raise_held(self) -> None:
        if self._held is not None:
            raise Interruption(self._held)


@contextmanager
def explaining_signals() -> Generator[None]:
    """Let SIGTERM and a lost connection end a command like Ctrl-C: with cleanup and a message."""
    signals = SignalGuard()
    signals.install()
    try:
        yield
    finally:
        signals.uninstall()


@contextmanager
def ignore_signals() -> Generator[None]:
    """Let a short cleanup finish."""
    if threading.current_thread() is not threading.main_thread():
        yield  # Python allows handlers only there.
        return
    previous = {number: signal.signal(number, signal.SIG_IGN) for number in SIGNALS}
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
