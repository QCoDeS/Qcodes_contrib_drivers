"""Classes mirroring the Kinesis GenericMotorCLI.

The motor status bits, the motor position limits, and the generic motor with what all
motors share (state, status bits, completion of motions).

Motion blocks by default, so sweeps work; with ``block=False`` a motion command
returns a :class:`Motion`, completed by the .NET completion callback.
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Callable
from concurrent.futures import InvalidStateError
from enum import STRICT, IntFlag
from typing import Any, ClassVar, Self

from ..dotnet_integration import DotNetObjectModule, DotNetParameter
from ..int_flag_parsers import create_int_flag_parsers
from ..motion import (
    Motion,
    MotionFailed,
    MotionStopped,
    held_for,
    idle_for,
    wait_for_motion,
)
from .DeviceManagerCLI import IGenericCoreDeviceCLI, IGenericDeviceCLI


class DCMotorStatusBits(IntFlag, boundary=STRICT):
    """Status bits of DC servo motors and filter flippers.

    Names follow the bits the .NET status properties read (``StatusBase``,
    ``DCStatus``: ``IsAtBackwardHWLimit`` reads bit 0, ``IsMovingForward``
    bit 4, ``IsSettled`` bit 13); the other bits follow the help text. The
    help's clockwise/counterclockwise does not map to one direction: it calls
    bit 0 the "CW" limit switch, which .NET reads as the backward limit, and
    bit 4 "moving clockwise", which .NET reads as moving forward. In the
    simulator, a filter flipper at its last position sets bit 1 (forward).

    .NET help: "DC Motor Status Bits" (``GetStatusBits()``).
    """

    BACKWARD_HARDWARE_LIMIT = 1 << 0  # help: CW hardware limit switch
    FORWARD_HARDWARE_LIMIT = 1 << 1  # help: CCW hardware limit switch
    MOVING_FORWARD = 1 << 4  # help: motor shaft moving clockwise
    MOVING_BACKWARD = 1 << 5  # help: motor shaft moving counterclockwise
    JOGGING_FORWARD = 1 << 6  # help: shaft jogging clockwise
    JOGGING_BACKWARD = 1 << 7  # help: shaft jogging counterclockwise
    HOMING = 1 << 9
    HOMED = 1 << 10
    TRACKING = 1 << 12  # DCStatus.IsTracking; not in the help
    SETTLED = 1 << 13  # DCStatus.IsSettled; not in the help
    POSITION_ERROR = 1 << 14  # DCStatus.IsPositionError; not in the help
    DIGITAL_INPUT_1 = 1 << 20  # general digital inputs
    DIGITAL_INPUT_2 = 1 << 21
    DIGITAL_INPUT_3 = 1 << 22
    DIGITAL_INPUT_4 = 1 << 23
    DIGITAL_INPUT_5 = 1 << 24  # DCStatus.IsCurrentLimitError reads this bit
    DIGITAL_INPUT_6 = 1 << 25
    ACTIVE = 1 << 29
    CHANNEL_ENABLED = 1 << 31


class StepperMotorStatusBits(IntFlag, boundary=STRICT):
    """Status bits of stepper motors, named as :class:`DCMotorStatusBits`.

    Plus software limits, motor connected, interlock and error.

    The software limits follow the help, in the order .NET uses for the
    hardware limits (bit 2 "CW" = backward); .NET's ``StepperStatus``
    software limit properties read the hardware limit bits 0 and 1 instead.

    .NET help: "Stepper Motor Status Bits" (``GetStatusBits()``).
    """

    BACKWARD_HARDWARE_LIMIT = 1 << 0  # help: CW hardware limit switch
    FORWARD_HARDWARE_LIMIT = 1 << 1  # help: CCW hardware limit switch
    BACKWARD_SOFTWARE_LIMIT = 1 << 2  # help: CW software limit switch
    FORWARD_SOFTWARE_LIMIT = 1 << 3  # help: CCW software limit switch
    MOVING_FORWARD = 1 << 4
    MOVING_BACKWARD = 1 << 5
    JOGGING_FORWARD = 1 << 6
    JOGGING_BACKWARD = 1 << 7
    MOTOR_CONNECTED = 1 << 8
    HOMING = 1 << 9
    HOMED = 1 << 10
    INTERLOCKED = 1 << 12  # StepperStatus.IsInterlocked; not in the help
    DIGITAL_INPUT_1 = 1 << 20
    DIGITAL_INPUT_2 = 1 << 21
    DIGITAL_INPUT_3 = 1 << 22
    DIGITAL_INPUT_4 = 1 << 23
    DIGITAL_INPUT_5 = 1 << 24
    DIGITAL_INPUT_6 = 1 << 25
    ACTIVE = 1 << 29
    ERROR = 1 << 30  # StepperStatus.IsError; not in the help
    CHANNEL_ENABLED = 1 << 31


class LimitsData(DotNetObjectModule):
    """Limits and travel mode of the motor.

    .NET: ``LimitsData``, read through ``IGenericMotor.MotorPositionLimits``.
    """

    def __init__(
        self, parent: GenericMotorCLI, name: str = "motor_position_limits"
    ) -> None:
        """The submodule ``name`` of ``parent``."""
        super().__init__(
            parent,
            name,
            dotnet_read_object=lambda: parent.dotnet_handle.MotorPositionLimits,
        )
        self.mode: DotNetParameter[str, Self] = self.add_parameter(
            "mode",
            parameter_class=DotNetParameter,
            dotnet_property="Mode",
            docstring="Travel mode: 'LinearRange', 'RotationalUnlimited' or "
            "'RotationalRange' (wraps at 360 deg).",
        )
        """Travel mode, 'LinearRange', 'RotationalUnlimited' or 'RotationalRange'."""
        self.direction: DotNetParameter[str, Self] = self.add_parameter(
            "direction",
            parameter_class=DotNetParameter,
            dotnet_property="Direction",
            docstring="Direction of rotational moves, e.g. 'Quickest'.",
        )
        """Direction of rotational moves, e.g. 'Quickest'."""
        self.limits_software_approach_policy: DotNetParameter[str, Self] = (
            self.add_parameter(
                "limits_software_approach_policy",
                parameter_class=DotNetParameter,
                dotnet_property="LimitsSoftwareApproachPolicy",
                docstring="How moves beyond the software limits are handled.",
            )
        )
        """How moves beyond the software limits are handled."""
        # .NET help: LimitsData.MinValue, MaxValue ("in Device Units")
        self.min_value: DotNetParameter[int, Self] = self.add_parameter(
            "min_value",
            parameter_class=DotNetParameter,
            dotnet_property="MinValue",
            docstring="Minimum position (device units; for flippers the first "
            "position).",
        )
        """Minimum position (device units; for flippers the first position)."""
        self.max_value: DotNetParameter[int, Self] = self.add_parameter(
            "max_value",
            parameter_class=DotNetParameter,
            dotnet_property="MaxValue",
            docstring="Maximum position (device units; for flippers the last "
            "position).",
        )
        """Maximum position (device units; for flippers the last position)."""


class GenericMotorCLI(IGenericCoreDeviceCLI, IGenericDeviceCLI):
    """A Kinesis motor: state, status bits, enabling, and the completion of motions.

    Subclasses set ``_status_bits_type`` to the device's status bit table.

    .NET: ``GenericMotorCLI`` (interface ``IGenericMotor``).
    """

    _dotnet_interface = "IGenericMotor"
    _status_bits_type: ClassVar[type[IntFlag]] = DCMotorStatusBits
    _idle_limit_s: ClassVar[float] = 5.0
    """A motion fails when the motor stays idle this long without its callback.

    Kinesis may ignore a command without an error (the simulated TDC001 with a
    CR1-Z6 ignores ``Home()``). Moving or homing resets the count, so an ongoing
    motion of any length is not affected; it must exceed the status lag (one
    polling period) and any settling before the callback.
    """

    motor_position_limits: LimitsData
    """Limits and travel mode of the motor."""
    state: DotNetParameter[str, Self]
    """Motor state, e.g. 'Idle', 'Moving', 'Homing'."""
    status_bits: DotNetParameter[list[str], Self]
    """Status bits as a list of names, e.g. ``['HOMED', 'CHANNEL_ENABLED']``."""
    enabled: DotNetParameter[bool, Self]
    """Whether the motor is enabled (powered)."""
    initializing: DotNetParameter[bool, Self]
    """Whether the motor is initializing."""
    terminated: DotNetParameter[bool, Self]
    """Whether the motor has been shut down."""

    def _add_parameters(self) -> None:
        super()._add_parameters()
        self._motions: set[Motion] = set()
        self._motions_lock = threading.Lock()
        self.motor_position_limits = self.add_submodule(
            "motor_position_limits", LimitsData(self)
        )
        self.state = self.add_parameter(
            "state",
            parameter_class=DotNetParameter,
            dotnet_property="State",
            max_val_age=0,
            docstring="Motor state, e.g. 'Idle', 'Moving', 'Homing'.",
        )
        self.status_bits = self.add_parameter(
            "status_bits",
            parameter_class=DotNetParameter,
            dotnet_getter="GetStatusBits",
            max_val_age=0,
            docstring="Status bits as a list of names, e.g. "
            "['HOMED', 'CHANNEL_ENABLED'].",
            **create_int_flag_parsers(self._status_bits_type),
        )
        self.enabled = self.add_parameter(
            "enabled",
            parameter_class=DotNetParameter,
            dotnet_property="IsEnabled",
            dotnet_setter=lambda on: (
                self.enable_device() if on else self.disable_device()
            ),
            max_val_age=0,
            docstring="Whether the motor is enabled (powered).",
        )
        self.initializing = self.add_parameter(
            "initializing",
            parameter_class=DotNetParameter,
            dotnet_property="Initializing",
            max_val_age=0,
            docstring="Whether the motor is initializing.",
        )
        self.terminated = self.add_parameter(
            "terminated",
            parameter_class=DotNetParameter,
            dotnet_property="Terminated",
            max_val_age=0,
            docstring="Whether the motor has been shut down.",
        )

    def is_moving(self) -> bool:
        """Whether the motor is moving, homing or jogging (``Status.IsInMotion``).

        .NET's ``Status.IsMoving`` covers moves only (status bits 4 and 5).
        """
        return bool(self.dotnet_handle.Status.IsInMotion)

    def enable_device(self, timeout_s: float = 2.0) -> None:
        """Enable the motor, and wait until Kinesis reports it enabled.

        Kinesis checks the polled status before each motion command, so a move
        right after ``EnableDevice()`` would fail with ``DeviceNotEnabledException``.

        Args:
            timeout_s: How long to wait for the report, in seconds.

        Raises:
            TimeoutError: Not reported enabled within ``timeout_s`` seconds.
        """
        self.dotnet_handle.EnableDevice()
        self._wait_until_enabled_is(True, timeout_s)

    def disable_device(self, timeout_s: float = 2.0) -> None:
        """Disable the motor, and wait until Kinesis reports it disabled.

        Pending motions fail with ``MotionStopped``; a motion ended this way gets
        no completion callback. Kinesis reports the change on its next status
        poll, so without the wait ``enabled()`` would still read True.

        Args:
            timeout_s: How long to wait for the report, in seconds.

        Raises:
            TimeoutError: Not reported disabled within ``timeout_s`` seconds.
        """
        self.dotnet_handle.DisableDevice()
        self._fail_pending_motions("was ended: the motor was disabled")
        self._wait_until_enabled_is(False, timeout_s)

    def _wait_until_enabled_is(self, enabled: bool, timeout_s: float) -> None:
        """Wait until Kinesis' polled ``IsEnabled`` is ``enabled``."""
        device = self.dotnet_handle
        deadline = time.monotonic() + timeout_s
        while bool(device.IsEnabled) != enabled:
            if time.monotonic() > deadline:
                state = "enabled" if enabled else "disabled"
                raise TimeoutError(f"{self.full_name}: not {state} after {timeout_s} s")
            time.sleep(0.05)

    def clear_device_exceptions(self) -> None:
        """Clear the last device exceptions, if any."""
        self.dotnet_handle.ClearDeviceExceptions()

    def _fail_pending_motions(self, reason: str) -> None:
        """Fail all pending motions with :class:`MotionStopped`.

        The device reports nothing.
        """
        with self._motions_lock:
            pending, self._motions = self._motions, set()
        for motion in pending:
            with contextlib.suppress(InvalidStateError):  # completed meanwhile
                motion.set_exception(MotionStopped(f"{motion.description} {reason}"))

    def _shut_down_device(self, device: Any) -> None:
        if hasattr(self, "_motions"):  # not if connecting failed before
            self._fail_pending_motions("was ended: the device was closed")
        super()._shut_down_device(device)

    def _end_when_idle(self, motion: Motion) -> None:
        """Complete ``motion`` with None once the motor has stopped by itself.

        For a motion without a completion callback, such as a continuous move
        that runs into a limit. The motor counts as stopped after
        ``_idle_limit_s`` idle: the status lags the command (in the simulator,
        0.4 s at the default polling rate). A thread watches it until the
        motion is done, also when ``stop()`` fails it.
        """
        idle = idle_for(self._idle_limit_s, self)

        def watch() -> None:
            while True:
                with contextlib.suppress(TimeoutError):
                    motion.exception(timeout=0.1)
                    return  # done: stopped, disabled or closed
                try:
                    stopped = idle()
                except Exception:  # closed meanwhile
                    return
                if stopped:
                    with self._motions_lock:
                        self._motions.discard(motion)
                    with contextlib.suppress(InvalidStateError):
                        motion.set_result(None)
                    return

        threading.Thread(
            target=watch, name=f"{self.full_name} {motion.description}", daemon=True
        ).start()

    def _dotnet_completion_callback(self, completed: Callable[[int], None]) -> Any:
        """``completed`` as the .NET ``Action<UInt64>`` a motion command takes."""
        from System import Action, UInt64

        return Action[UInt64](completed)

    def _completed(self, motion: Motion, command_id: int) -> None:
        """Complete ``motion`` from its callback, or fail it with the device's error.

        Runs on a .NET thread. The help's examples call
        ``ThrowLastDeviceException()`` after a motion's callback.

        Drops the motion's delegate, which has fired: it holds this callback,
        which holds the motion, a cycle through pythonnet that neither garbage
        collector sees (about 2 kB per motion). A motion that ends otherwise
        keeps its delegate, since Kinesis may still call it, also after the
        device was closed.
        """
        motion._callback = None
        if getattr(self, "_device", None) is None:  # closed; close() failed it
            return
        with self._motions_lock:
            self._motions.discard(motion)
        try:
            self.dotnet_handle.ThrowLastDeviceException()
        except Exception as error:  # Kinesis' exception, as raised
            with contextlib.suppress(InvalidStateError):  # failed by stop()
                motion.set_exception(error)
            return
        with contextlib.suppress(InvalidStateError):  # failed by stop()
            motion.set_result(int(command_id))

    def _start_motion(
        self,
        description: str,
        start: Callable[[Any], Any],
        block: bool,
        timeout: float | None,
        track: bool = True,
    ) -> Motion:
        """Start a .NET motion command with a completion callback; wait if ``block``."""
        motion = Motion(description)
        motion._callback = self._dotnet_completion_callback(
            lambda command_id: self._completed(motion, command_id)
        )
        with self._motions_lock:
            # An earlier error is not this one's. Kinesis keeps one error per
            # device, so a pending motion's is left for its own callback.
            if not self._motions:
                self.dotnet_handle.ClearDeviceExceptions()
        if track:
            with self._motions_lock:
                self._motions.add(motion)
        try:
            motion.command_id = int(start(motion._callback))
        except Exception:
            with self._motions_lock:
                self._motions.discard(motion)
            raise
        if block:
            self._wait_for_motion(motion, timeout)
        return motion

    def _stop_immediately(self) -> None:
        """Stop at once (Ctrl+C while waiting); motors that can stop override this."""

    def _disabled_for(self, seconds: float) -> Callable[[], bool]:
        """A check that is True once the motor was disabled ``seconds``."""
        return held_for(seconds, lambda: not self.dotnet_handle.IsEnabled)

    def _motion_failure(
        self, disabled: Callable[[], bool], idle: Callable[[], bool]
    ) -> str | None:
        """Why a motion cannot complete, or None.

        The motor was disabled for two polling periods (``disabled``; the status
        lags ``enable_device()``), or it stayed idle ``_idle_limit_s`` without
        the motion's callback (``idle``, from :func:`idle_for`).
        """
        if disabled():
            return "the motor was disabled, which ends a motion without its callback"
        if idle():
            return (
                f"the motor stayed idle for {self._idle_limit_s} s without "
                f"completing it; the device may have ignored the command"
            )
        return None

    def _wait_for_motion(
        self,
        motion: Motion,
        timeout: float | None,
        finished: Callable[[], bool] = lambda: False,
        watch: bool = True,
    ) -> None:
        """Wait for ``motion`` (see :func:`wait_for_motion`); Ctrl+C stops the motor.

        With ``watch``, the motion fails when the motor is disabled or stays
        idle without its callback; ``stop()`` waits without, since either ends
        a stop.
        """
        disabled = self._disabled_for(2 * self._polling_rate_ms / 1000)
        idle = idle_for(self._idle_limit_s, self)

        def failure() -> str | None:
            return self._motion_failure(disabled, idle) if watch else None

        try:
            wait_for_motion(motion, timeout, failure, finished)
        except MotionFailed:
            with self._motions_lock:
                self._motions.discard(motion)
            raise
        except KeyboardInterrupt:
            self._stop_immediately()
            raise
