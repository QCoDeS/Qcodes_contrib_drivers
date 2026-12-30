"""Motions of motion controllers: the handle a non-blocking motion command returns.

A motion command returns a :class:`Motion`, a ``concurrent.futures.Future``
completed by the device's completion signal; ``stop()`` fails it with
:class:`MotionStopped`; :func:`wait_for_motion` waits for it while checking the
motor. Nothing here depends on a vendor API.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable
from concurrent.futures import Future, InvalidStateError
from typing import Any, Protocol


class MotionStopped(Exception):
    """The motion was ended by ``stop()`` (set on its :class:`Motion`)."""


class MotionFailed(Exception):
    """The motion cannot complete, and Kinesis reports nothing.

    Set on its :class:`Motion`.

    The motor was disabled while it moved, which ends the motion without its
    completion callback and without a device exception; or the motor stayed
    idle too long without the callback, as when the device ignores the
    command. An error Kinesis does
    report fails the motion with the .NET exception itself, such as
    ``MoveTimeoutException``.
    """


class Motion(Future["int | None"]):
    """A motion started on the device (a ``concurrent.futures.Future``).

    Completed by the device's completion callback; ``result()`` returns the
    .NET command id. A motion ended by ``stop()`` fails with
    :class:`MotionStopped`. Use ``done()``, ``result(timeout)``,
    ``add_done_callback()`` (runs on a .NET thread), or
    ``await asyncio.wrap_future(motion)``.

    Args:
        description: The motion as called, such as ``'move_to(5)'``, for messages.
    """

    def __init__(self, description: str) -> None:
        """Arguments as in the class docstring."""
        super().__init__()
        self.description = description
        self.command_id: int | None = None
        self._callback: Any = None  # the device's callback, kept alive until it fires
        self.set_running_or_notify_cancel()  # a started motion cannot be cancelled

    def __repr__(self) -> str:
        """The description and the state."""
        return f"<Motion {self.description}: {self._state.lower()}>"


def wait_for_motion(
    motion: Motion,
    timeout: float | None,
    failure: Callable[[], str | None],
    finished: Callable[[], bool] = lambda: False,
    step_s: float = 0.1,
) -> None:
    """Wait until ``motion`` is done, checking the motor every ``step_s`` seconds.

    Args:
        motion: The motion to wait for.
        timeout: Raise ``TimeoutError`` after this many seconds; None waits for
            ever.
        failure: Returns why the motion cannot complete (e.g. the motor was
            disabled), or None. The motion then fails with :class:`MotionFailed`.
        finished: Returns True when the motion is over although no callback
            came (``stop()`` on an idle motor). The motion then completes with
            None.
        step_s: Seconds between the checks.

    Raises:
        TimeoutError: Not done within ``timeout``; the motion continues.
        MotionFailed: ``failure`` gave a reason.
        MotionStopped: The motion was ended by ``stop()``.
        Exception: The .NET exception Kinesis reported after the motion.
    """
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        wait = step_s if deadline is None else min(step_s, deadline - time.monotonic())
        if wait <= 0:
            if motion.done():  # failed or finished by the last check
                motion.result()
                return
            raise TimeoutError(
                f"{motion.description} not done after {timeout} s; it "
                f"continues, stop() ends it"
            )
        try:
            motion.result(timeout=wait)
            return
        except TimeoutError:
            pass
        reason = failure()
        with contextlib.suppress(InvalidStateError):  # completed meanwhile
            if reason is not None:
                motion.set_exception(MotionFailed(f"{motion.description}: {reason}"))
            elif finished():
                motion.set_result(None)


class _Movable(Protocol):
    def is_moving(self) -> bool: ...


def held_for(seconds: float, condition: Callable[[], bool]) -> Callable[[], bool]:
    """A check that is True once ``condition`` held ``seconds`` without a break.

    The status of a device lags its commands (one polling period), so a single
    reading proves little.
    """
    since: float | None = None

    def check() -> bool:
        nonlocal since
        if not condition():
            since = None
            return False
        now = time.monotonic()
        if since is None:
            since = now
        return now - since >= seconds

    return check


def idle_for(seconds: float, motor: _Movable) -> Callable[[], bool]:
    """A check for :func:`wait_for_motion`: True once ``motor`` was idle ``seconds``."""
    return held_for(seconds, lambda: not motor.is_moving())
