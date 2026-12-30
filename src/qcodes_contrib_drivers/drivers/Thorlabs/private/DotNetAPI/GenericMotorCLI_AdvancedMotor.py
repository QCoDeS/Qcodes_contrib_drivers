"""The Kinesis advanced motor: position, motion and the motor's settings.

They're in real-world units (mm or degrees, from the stage configuration).

Motion: ``move_to``, ``move_by``, ``home``, ``jog``, ``move_continuous``,
``stop``, ``is_moving``, the names the Thorlabs C drivers and pylablib share, so
scripts work across drivers; blocking by default; with ``block=False`` they
return a ``Motion`` (see ``GenericMotorCLI``).
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable
from decimal import ROUND_CEILING, Decimal
from typing import Any, ClassVar, Self, cast

from qcodes.parameters import Parameter
from qcodes.validators import Bool

from ..dotnet_integration import (
    DecimalNumbers,
    DotNetObjectModule,
    DotNetParameter,
    decimal_numbers_within,
    from_dotnet_decimal,
    to_dotnet_decimal,
)
from ..motion import Motion, idle_for
from .GenericMotorCLI import GenericMotorCLI
from .GenericMotorCLI_ControlParameters import (
    HomeParameters,
    JogParameters,
    LimitSwitchParameters,
    VelocityParameters,
)
from .kinesis_dotnet import close_stage_names, stage_names, warn_at_caller

_DIRECTIONS = {"forward": "Forward", "reverse": "Backward"}


DEVICE_PARAMETERS = "UseDeviceSettings"
STORED_SETTINGS = "UseFileSettings"


def settings_source(
    startup_settings_mode: str, working_settings_load_option: str
) -> str:
    """Where the settings come from: the device, or the PC.

    Returns :data:`DEVICE_PARAMETERS` or :data:`STORED_SETTINGS`.

    Args:
        startup_settings_mode: The driver's ``startup_settings_mode``.
        working_settings_load_option: The loaded configuration's
            ``WorkingSettingsLoadOption``: the device's "Settings preference"
            in the Kinesis application, whatever mode was loaded.
    """
    if startup_settings_mode == "UseConfiguredSettings":
        startup_settings_mode = working_settings_load_option
    if startup_settings_mode in (DEVICE_PARAMETERS, STORED_SETTINGS):
        return startup_settings_mode
    raise ValueError(
        f"Kinesis reports the settings source {startup_settings_mode!r}, expected "
        f"{DEVICE_PARAMETERS!r} or {STORED_SETTINGS!r}; pass one of them as "
        f"startup_settings_mode"
    )


def stage_to_write(
    source: str,
    actuator_name: str | None,
    configured: str,
    integrated: str | None,
    device: str,
    no_stage_advice: str | None = None,
) -> str | None:
    """The stage whose settings connecting writes to the device, or None.

    Args:
        source: :func:`settings_source`.
        actuator_name: The stage the caller chose, or None.
        configured: The stage stored in Kinesis for the device; 'Default' if
            none (a generic scaling, positions do not match a real stage).
        integrated: The stage built into the device (K10CR1), or None.
        device: Names the device in messages.
        no_stage_advice: What to do when no stage is known, if the device type
            knows better than "set the stage there" (the TST001 with old firmware).

    Raises:
        ValueError: ``actuator_name`` with the device's own parameters, which
            would need a write; the message names the ways out.

    Warns:
        UserWarning: No stage known, so positions are in a generic scaling; or
            ``actuator_name`` differs from the stage stored in Kinesis.
    """
    if source == DEVICE_PARAMETERS:
        if actuator_name is not None:
            raise ValueError(
                f"{device}: actuator_name {actuator_name!r} needs the stage's "
                f"settings written to the device, but Kinesis is to use the "
                f"device's own parameters. Either leave out actuator_name and choose "
                f"the stage in the Kinesis application (it asks when it first loads "
                f"the device; 'Purge settings' lets you choose again), or pass "
                f"startup_settings_mode='UseFileSettings', or set the device's "
                f"'Settings preference' in the Kinesis application to 'Use Stored "
                f"Settings'."
            )
        if configured == "Default":
            warn_at_caller(
                f"{device}: no stage set in the Kinesis application, so positions "
                f"are in a generic scaling. "
                + (
                    no_stage_advice
                    or "Set the stage there, or pass actuator_name with "
                    "startup_settings_mode='UseFileSettings'."
                ),
            )
        return None
    if actuator_name is None:
        stage = configured if configured != "Default" else integrated
        if stage is None:  # writing the generic settings would only overwrite
            warn_at_caller(
                f"{device}: no stage set in the Kinesis application, so positions "
                f"are in a generic scaling and nothing is written to the device. "
                + (no_stage_advice or "Set the stage there, or pass actuator_name."),
            )
        return stage
    if configured not in ("Default", actuator_name):
        warn_at_caller(
            f"{device}: actuator_name {actuator_name!r} differs from the stage set "
            f"in the Kinesis application ({configured!r}); using {actuator_name!r}. "
            f"A wrong stage scales all positions.",
        )
    return actuator_name


class KinesisDeviceLimitsWarning(UserWarning):
    """The velocity and acceleration maxima are the device's current settings.

    Warned at connect when Kinesis reports them instead of the stage's limits (see
    :func:`device_settings_maximum`). Each motor driver's module exports it; silence
    it with ``warnings.filterwarnings("ignore", category=KinesisDeviceLimitsWarning)``
    after ``from ...thorlabs_tst001_dotnet import KinesisDeviceLimitsWarning``.
    """


def device_settings_maximum(
    value: float | Decimal,
    value_in_device_units: float,
    stage: str,
    to_real: Callable[[float | Decimal], float | Decimal],
) -> float | Decimal | None:
    """A velocity or acceleration maximum of ``AdvancedMotorLimits``, in real units.

    When Kinesis doesn't load the stage's settings from its settings file, as with
    the device's own parameters and, depending on the device's earlier state, with
    the stage already stored for the device, it reports the device's current
    velocity and acceleration as the maxima, in device units, under the stage's
    real units, and the members ending in
    ``_DeviceUnit`` read 0 (Kinesis 1.14.60: a TST001 and the Kinesis Simulator,
    ``VelocityMaximum`` 116736 for 0.25 mm/s). Converted, they bound the parameters
    by what the device holds, rounded up to 4 significant digits, since Kinesis'
    conversion loses the last digit (0.099999 for the device's 0.1 mm/s²).

    Args:
        value: The maximum Kinesis reports.
        value_in_device_units: Its ``…_DeviceUnit`` counterpart.
        stage: The stage loaded; 'Default' if none.
        to_real: Converts device units to real units (the device's
            ``UnitConverter``).

    Returns:
        ``value`` when Kinesis loaded the stage's limits; converted when it
        reports the device's settings; ``None`` without a stage ('Default'),
        where positions and velocities are in device units anyway.
    """
    if value == 0 or value_in_device_units != 0:
        return value
    if stage == "Default":
        return None
    real = Decimal(str(to_real(value)))
    digits = 4 - real.adjusted() - 1
    rounded = real.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_CEILING)
    return float(rounded) if isinstance(value, float) else rounded


def wrap_degrees(position: float | Decimal) -> float | Decimal:
    """``position`` in [0, 360), for ``float`` and ``Decimal`` alike.

    ``Decimal`` keeps the dividend's sign in ``%`` (``Decimal('-10') % 360`` is
    ``Decimal('-10')``), and a float just below 0 rounds to 360.0
    (``-1e-17 % 360``).
    """
    wrapped = position % 360
    if wrapped < 0:
        wrapped += 360
    if wrapped >= 360:
        wrapped -= 360
    return wrapped


_STOP_AT_CLOSE_TIMEOUT_MS = 10_000
"""How long ``close()`` waits for a moving motor to stop."""
_STOP_PENDING_AT_CLOSE_TIMEOUT_MS = 1_000
"""How long ``close()`` waits when only a motion of ours is pending.

``Stop(Int32)`` on an idle motor waits its whole timeout and then raises
``MoveTimeoutException`` (Kinesis Simulator, Kinesis 1.14.60), so this is short.
"""


class AxisNotHomedError(Exception):
    """A move was requested on a stage that must be homed first."""


class RotationalStageValidator(DecimalNumbers):
    """Positions of a stage that wraps at 360 deg: any value, taken modulo 360."""

    def __init__(self) -> None:
        """Nothing to set up beyond the base class."""
        super().__init__()

    def __repr__(self) -> str:
        """What the validator accepts."""
        return "<RotationalStageValidator: any value, taken modulo 360>"


class AdvancedMotorLimits(DotNetObjectModule):
    """Travel and dynamic limits of the stage, and its units.

    .NET: ``AdvancedMotorLimits``.
    """

    def __init__(
        self, parent: GenericAdvancedMotorCLI, name: str = "advanced_motor_limits"
    ) -> None:
        """The submodule ``name`` of ``parent``."""
        super().__init__(
            parent,
            name,
            dotnet_read_object=lambda: parent.dotnet_handle.AdvancedMotorLimits,
        )
        self.length_units: DotNetParameter[str, Self] = self.add_parameter(
            "length_units",
            parameter_class=DotNetParameter,
            dotnet_property="LengthUnits",
            docstring="Unit of positions and distances.",
        )
        """Unit of positions and distances."""
        self.velocity_units: DotNetParameter[str, Self] = self.add_parameter(
            "velocity_units",
            parameter_class=DotNetParameter,
            dotnet_property="VelocityUnits",
            docstring="Unit of velocities.",
        )
        """Unit of velocities."""
        self.acceleration_units: DotNetParameter[str, Self] = self.add_parameter(
            "acceleration_units",
            parameter_class=DotNetParameter,
            dotnet_property="AccelerationUnits",
            docstring="Unit of accelerations.",
        )
        """Unit of accelerations."""
        self.length_minimum: DotNetParameter[float, Self] = self.add_parameter(
            "length_minimum",
            parameter_class=DotNetParameter,
            dotnet_property="LengthMinimum",
            unit=self.length_units(),
            docstring="Minimum position.",
        )
        """Minimum position."""
        self.length_maximum: DotNetParameter[float, Self] = self.add_parameter(
            "length_maximum",
            parameter_class=DotNetParameter,
            dotnet_property="LengthMaximum",
            unit=self.length_units(),
            docstring="Maximum position.",
        )
        """Maximum position."""
        self.velocity_maximum: DotNetParameter[float | None, Self] = self.add_parameter(
            "velocity_maximum",
            parameter_class=DotNetParameter,
            dotnet_property="VelocityMaximum",
            unit=self.velocity_units(),
            get_parser=parent._device_settings_parser("Velocity"),
            docstring="Maximum velocity. When Kinesis didn't load the stage's limits "
            "(always with 'UseDeviceSettings', at times with the stored stage), the "
            "device's current velocity, or None without a stage "
            "(KinesisDeviceLimitsWarning).",
        )
        """Maximum velocity; the device's current one when Kinesis didn't load it."""
        self.acceleration_maximum: DotNetParameter[float | None, Self] = (
            self.add_parameter(
                "acceleration_maximum",
                parameter_class=DotNetParameter,
                dotnet_property="AccelerationMaximum",
                unit=self.acceleration_units(),
                get_parser=parent._device_settings_parser("Acceleration"),
                docstring="Maximum acceleration. When Kinesis didn't load the stage's "
                "limits (always with 'UseDeviceSettings', at times with the stored "
                "stage), the device's current acceleration, or None without a stage "
                "(KinesisDeviceLimitsWarning).",
            )
        )
        """Maximum acceleration; the device's own when Kinesis didn't load it."""


class MotorStatus(DotNetObjectModule):
    """Values of the motor's status object (a new snapshot per read).

    The status flags are in the instrument's ``status_bits``; the object's ``Velocity``
    (device units) is not exposed.

    .NET: ``Status`` (``DCStatus``, ``StepperStatus``, ``KCubeDCStatus``, ...).
    """

    def __init__(self, parent: GenericAdvancedMotorCLI, name: str = "status") -> None:
        """The submodule ``name`` of ``parent``."""
        super().__init__(
            parent, name, dotnet_read_object=lambda: parent.dotnet_handle.Status
        )
        if (
            self._dotnet_bound_object().GetType().GetProperty("MotorCurrent")
            is not None
        ):
            # .NET help: KCubeDCStatus.MotorCurrent ("the motor current in mA")
            self.motor_current: DotNetParameter[int, Self] = self.add_parameter(
                "motor_current",
                parameter_class=DotNetParameter,
                dotnet_property="MotorCurrent",
                unit="mA",
                max_val_age=0,
                docstring="Motor current (0 if the controller does not report it).",
            )
            """Motor current (0 if the controller does not report it)."""


class GenericAdvancedMotorCLI(GenericMotorCLI):
    """A Kinesis motor in real-world units.

    Position, homing, moves, and its settings (velocity, jog, homing, limit switches).

    .NET: ``GenericAdvancedMotorCLI`` (interface ``IGenericAdvancedMotor``).
    """

    _dotnet_interface = "IGenericAdvancedMotor"
    _needs_startup_mode = True
    _integrated_stage_name: ClassVar[str | None] = None
    """The Kinesis stage name of a device with a built-in stage, such as the K10CR1,
    used when Kinesis has no stage configured."""
    _stage: str = "Default"
    """The stage loaded when connecting; 'Default' if none."""

    advanced_motor_limits: AdvancedMotorLimits
    """Travel and dynamic limits of the stage, and its units."""
    velocity_parameters: VelocityParameters
    """Velocity profile of moves."""
    jog_parameters: JogParameters
    """Jog settings."""
    home_parameters: HomeParameters
    """Homing settings."""
    limit_switch_parameters: LimitSwitchParameters
    """Limit switch settings."""
    status: MotorStatus
    """Values of the status object; its flags are in ``status_bits``."""
    position: DotNetParameter[float, Self]
    """Position of the stage; setting it moves there (see ``move_to``)."""
    wait_for_movement: Parameter[bool, Self]
    """Whether setting position waits until the move is done."""
    backlash: DotNetParameter[float, Self]
    """Backlash distance."""
    needs_homing: DotNetParameter[bool, Self]
    """Whether the stage must be homed before moves."""
    can_home: DotNetParameter[bool, Self]
    """Whether the stage can be homed."""
    actuator_name: Parameter[str, Self]
    """The stage loaded when connecting; 'Default' if none."""

    def _device_settings_parser(
        self, unit_type: str
    ) -> Callable[[float | Decimal], float | Decimal | None]:
        """``get_parser`` of a velocity or acceleration maximum.

        See :func:`device_settings_maximum`.
        """

        def parse(value: float | Decimal) -> float | Decimal | None:
            return device_settings_maximum(
                value,
                self._reported_maximum(f"{unit_type}Maximum_DeviceUnit"),
                self._stage,
                lambda raw: self._device_units_to_real(raw, unit_type),
            )

        return parse

    def _device_units_to_real(
        self, value: float | Decimal, unit_type: str
    ) -> float | Decimal:
        """``value`` in device units as a real ``unit_type``.

        ``unit_type`` is 'Velocity' or 'Acceleration'; the device's
        ``UnitConverter`` converts.
        """
        converter = self.dotnet_handle.UnitConverter
        real = converter.DeviceUnitToReal(
            to_dotnet_decimal(value), getattr(type(converter).UnitType, unit_type)
        )
        return from_dotnet_decimal(real, isinstance(value, float))

    def _add_parameters(self) -> None:
        super()._add_parameters()
        self.advanced_motor_limits = self.add_submodule(
            "advanced_motor_limits", AdvancedMotorLimits(self)
        )
        self.velocity_parameters = self.add_submodule(
            "velocity_parameters", VelocityParameters(self)
        )
        self.jog_parameters = self.add_submodule("jog_parameters", JogParameters(self))
        self.home_parameters = self.add_submodule(
            "home_parameters", HomeParameters(self)
        )
        self.limit_switch_parameters = self.add_submodule(
            "limit_switch_parameters", LimitSwitchParameters(self)
        )
        self.status = self.add_submodule("status", MotorStatus(self))
        length_units = self.advanced_motor_limits.length_units()

        self.position = self.add_parameter(
            "position",
            parameter_class=DotNetParameter,
            dotnet_property="Position",
            dotnet_setter=self._set_position,
            unit=length_units,
            vals=self._position_validator(),
            max_val_age=0,
            docstring="Position of the stage. Setting it moves there; it blocks "
            "until the move is done unless wait_for_movement is False (see also "
            "move_to).",
        )
        self.wait_for_movement = self.add_parameter(
            "wait_for_movement",
            parameter_class=Parameter,
            set_cmd=None,
            initial_cache_value=True,
            vals=Bool(),
            docstring="Whether setting position waits until the move is done.",
        )
        self.backlash = self.add_parameter(
            "backlash",
            parameter_class=DotNetParameter,
            dotnet_getter="GetBacklash",
            dotnet_setter="SetBacklash",
            unit=length_units,
            docstring="Backlash distance.",
        )
        self.needs_homing = self.add_parameter(
            "needs_homing",
            parameter_class=DotNetParameter,
            dotnet_property="NeedsHoming",
            docstring="Whether the stage must be homed before moves.",
        )
        self.can_home = self.add_parameter(
            "can_home",
            parameter_class=DotNetParameter,
            dotnet_property="CanHome",
            docstring="Whether the stage can be homed.",
        )
        self.actuator_name = self.add_parameter(
            "actuator_name",
            get_cmd=lambda: self._stage,
            set_cmd=False,
            docstring="The stage loaded when connecting, as named in Kinesis; "
            "'Default' if none (positions in a generic scaling). It scales every "
            "position, so snapshots record it.",
        )

    def _configure_stage(self, serial_number: str, actuator_name: str | None) -> None:
        """Load the stage configuration as ``startup_settings_mode`` says.

        See :meth:`_load_stage`. Then warn if Kinesis reports the device's
        settings as the velocity and acceleration maxima.

        Warns:
            KinesisDeviceLimitsWarning: See :func:`device_settings_maximum`.
        """
        self._stage = self._load_stage(serial_number, actuator_name)
        maximum = self._reported_maximum("VelocityMaximum")
        reported_raw = self._reported_maximum("VelocityMaximum_DeviceUnit") == 0
        if self._stage != "Default" and maximum != 0 and reported_raw:
            self._warn_device_limits()

    def _load_stage(self, serial_number: str, actuator_name: str | None) -> str:
        """Load the stage configuration as ``startup_settings_mode`` says.

        Kinesis converts device units (encoder counts) to mm or degrees with the
        stage's scaling. A stage stored in Kinesis for this device scales right
        as loaded; a stage chosen here takes effect only with its settings
        written to the device (``SetSettings``, working memory, not the EEPROM),
        as in the Kinesis help's example. So the settings source decides
        (:func:`stage_to_write`): the device's own parameters write nothing;
        stored settings write the stage's settings, as the Kinesis application
        does when it loads the device.

        Returns:
            The stage loaded; 'Default' if none.

        Raises:
            ValueError: ``actuator_name`` with the device's own parameters as
                the source; or ``actuator_name`` is not a Kinesis stage name
                (names are case-sensitive).

        Warns:
            UserWarning: See :func:`stage_to_write`.
        """
        device = self.dotnet_handle
        startup_mode = self._startup_mode()  # raises if startup_settings_mode is None
        configuration = device.LoadMotorConfiguration(serial_number, startup_mode)
        configured = str(configuration.DeviceSettingsName)
        source = settings_source(
            str(startup_mode), str(configuration.WorkingSettingsLoadOption)
        )
        if actuator_name is not None and source == STORED_SETTINGS:
            # before stage_to_write warns that it differs from the stored stage
            self._check_stage_for_device(serial_number, actuator_name, actuator_name)
        stage = stage_to_write(
            source,
            actuator_name,
            configured,
            self._integrated_stage_name,
            f"{self.full_name} ({serial_number})",
            self._no_stage_advice(),
        )
        if stage is None:
            return configured
        if stage != configured:
            if actuator_name is None:  # the device's built-in stage
                self._check_stage_for_device(serial_number, stage, actuator_name)
            configuration.DeviceSettingsName = stage
            # Its return value says nothing: on the TST001 it's False although the
            # settings load. A name Kinesis can't load falls back to 'Default'
            # (Kinesis Simulator, Kinesis 1.14.60), so the name read back decides.
            configuration.UpdateCurrentConfiguration()
            if str(configuration.DeviceSettingsName) != stage:
                if actuator_name is None:  # the device's built-in stage
                    raise ValueError(
                        f"{self.full_name}: Kinesis can't load the built-in stage "
                        f"{stage!r}; pass actuator_name, or set the stage in the "
                        f"Kinesis application"
                    )
                close = [
                    name
                    for name in close_stage_names(
                        self._kinesis_directory, self._device_type_id(), stage
                    )
                    if name != stage
                ]
                hint = (
                    f"; did you mean {' or '.join(map(repr, close))}?" if close else ""
                )
                raise ValueError(
                    f"{self.full_name}: Kinesis can't load actuator_name {stage!r} "
                    f"(stage names are case-sensitive){hint}; "
                    f"{self._stages_hint()}"
                )
        # The three-argument form, as in Thorlabs' examples: it also updates the
        # sequencer's actors. True: to the device; False: not to its EEPROM.
        device.SetSettings(device.MotorDeviceSettings, True, False)
        time.sleep(0.5)
        return stage

    def _warn_device_limits(self) -> None:
        """Warn that the device's current velocity and acceleration bound them."""
        limits = self.dotnet_handle.AdvancedMotorLimits
        velocity, acceleration = (
            self._device_settings_parser(unit_type)(
                self._reported_maximum(f"{unit_type}Maximum")
            )
            for unit_type in ("Velocity", "Acceleration")
        )
        warn_at_caller(
            f"{self.full_name}: Kinesis didn't load the limits of {self._stage!r}; "
            f"it reports the device's current velocity and acceleration as the "
            f"maxima instead, so max_velocity and acceleration are bounded by "
            f"{velocity} {limits.VelocityUnits} and {acceleration} "
            f"{limits.AccelerationUnits}. "
            f"{type(getattr(self, 'root_instrument', self)).__name__}"
            f".available_stages() gives the stage's limits.",
            KinesisDeviceLimitsWarning,
        )

    def _reported_maximum(self, member: str) -> float:
        """A maximum of ``AdvancedMotorLimits`` as Kinesis reports it.

        ``Decimal`` in real units, or ``Int32`` for the members in device units.
        """
        value = getattr(self.dotnet_handle.AdvancedMotorLimits, member)
        if isinstance(value, int | float):
            return float(value)
        return float(from_dotnet_decimal(value))

    def _no_stage_advice(self) -> str | None:
        """What to do when no stage is known, for this device; None: the default."""
        return None

    def _stage_maximum(self, unit_type: str) -> float | None:
        """The stage's velocity or acceleration maximum, if Kinesis loaded it.

        ``None`` when ``advanced_motor_limits`` holds the device's own settings
        instead (see :func:`device_settings_maximum`), or nothing.
        """
        value = self._reported_maximum(f"{unit_type}Maximum")
        loaded = self._reported_maximum(f"{unit_type}Maximum_DeviceUnit") != 0
        return value if loaded and value != 0 else None

    def _check_stage_for_device(
        self, serial_number: str, stage: str, actuator_name: str | None
    ) -> None:
        """Refuse a stage Kinesis doesn't list for this device type.

        Kinesis loads any stage's settings into any motor controller, e.g. a DC
        servo stage's into a TST001 stepper, with its phase powers (Kinesis
        Simulator, Kinesis 1.14.60). Stages added in Kinesis' custom settings file
        aren't listed and are refused too. Skipped when the list can't be read.

        Raises:
            ValueError: ``stage`` isn't in the device type's list.
        """
        device_type = serial_number[:2]
        known = stage_names(self._kinesis_directory, device_type)
        if not known or stage in known:
            return
        close = close_stage_names(self._kinesis_directory, device_type, stage)
        hint = f"; did you mean {' or '.join(map(repr, close))}?" if close else ""
        what = "actuator_name" if actuator_name is not None else "the stage"
        raise ValueError(
            f"{self.full_name}: {what} {stage!r} is not a stage Kinesis lists for "
            f"this device (type {device_type}; names are "
            f"case-sensitive){hint}; {self._stages_hint()}"
        )

    def _stages_hint(self) -> str:
        """Where the stage names are listed, for error messages."""
        # The instrument's class: a channel (BSC20x) has no available_stages().
        instrument = getattr(self, "root_instrument", self)
        return f"{type(instrument).__name__}.available_stages() lists them"

    def _position_validator(self) -> DecimalNumbers:
        mode = self.motor_position_limits.mode()
        if mode == "RotationalRange":
            return RotationalStageValidator()
        if mode == "RotationalUnlimited":
            return DecimalNumbers()
        limits = self.advanced_motor_limits
        return decimal_numbers_within(limits.length_minimum(), limits.length_maximum())

    def _set_position(self, position: float | Decimal) -> None:
        self.move_to(position, block=self.wait_for_movement())

    def _check_homed(self) -> None:
        device = self.dotnet_handle
        homed = int(device.GetStatusBits()) & self._status_bits_type["HOMED"]
        if device.NeedsHoming and not homed:
            raise AxisNotHomedError("The stage must be homed first (home()).")

    def _motor_direction(self, direction: str) -> Any:
        if direction not in _DIRECTIONS:
            raise ValueError(
                f"direction must be one of {list(_DIRECTIONS)}, got {direction!r}"
            )
        from Thorlabs.MotionControl.GenericMotorCLI import MotorDirection

        return getattr(MotorDirection, _DIRECTIONS[direction])

    def move_to(
        self,
        position: float | Decimal,
        block: bool = True,
        timeout: float | None = None,
    ) -> Motion:
        """Move to ``position``.

        Args:
            position: Target position (in ``position.unit``). Rotational
                stages take it modulo 360.
            block: Wait until the move is done.
            timeout: With ``block``: raise ``TimeoutError`` after this many
                seconds (the move continues; ``stop()`` ends it).

        Returns:
            The motion; done when the move has completed.

        Raises:
            AxisNotHomedError: The stage must be homed first.
        """
        self.position.validate(cast(Any, position))  # a Decimal too
        self._check_homed()
        if isinstance(self.position.vals, RotationalStageValidator):
            position = wrap_degrees(position)
        device = self.dotnet_handle
        return self._start_motion(
            f"move_to({position})",
            lambda done: device.MoveTo(to_dotnet_decimal(position), done),
            block,
            timeout,
        )

    def move_by(
        self, distance: float, block: bool = True, timeout: float | None = None
    ) -> Motion:
        """Move by ``distance``.

        Args:
            distance: Distance (in ``position.unit``); negative moves in reverse.
            block: Wait until the move is done.
            timeout: With ``block``: raise ``TimeoutError`` after this many
                seconds (the move continues; ``stop()`` ends it).

        Returns:
            The motion; done when the move has completed.

        Raises:
            AxisNotHomedError: The stage must be homed first.
        """
        self._check_homed()
        device = self.dotnet_handle
        if distance == 0:
            motion = Motion("move_by(0)")
            motion.set_result(None)
            return motion
        direction = self._motor_direction("forward" if distance > 0 else "reverse")
        return self._start_motion(
            f"move_by({distance})",
            lambda done: device.MoveRelative(
                direction, to_dotnet_decimal(abs(distance)), done
            ),
            block,
            timeout,
        )

    def home(self, block: bool = True, timeout: float | None = None) -> Motion:
        """Home the stage.

        Args:
            block: Wait until the motion is done.
            timeout: With ``block``: raise ``TimeoutError`` after this many
                seconds (the motion continues; ``stop()`` ends it).

        Returns:
            The motion; done when homing has completed.
        """
        device = self.dotnet_handle
        return self._start_motion("home()", device.Home, block, timeout)

    def jog(
        self,
        direction: str = "forward",
        block: bool = True,
        timeout: float | None = None,
    ) -> Motion:
        """Jog with the settings in ``jog_parameters``.

        Args:
            direction: 'forward' or 'reverse'.
            block: Wait until the jog is done; only in 'SingleStep' jog mode, since
                continuous jogs run until ``stop()``.
            timeout: When blocking: raise ``TimeoutError`` after this many seconds
                (the jog continues; ``stop()`` ends it).

        Returns:
            The motion; done when the jog has completed.

        Raises:
            ValueError: ``direction`` is neither 'forward' nor 'reverse'.
        """
        device = self.dotnet_handle
        dotnet_direction = self._motor_direction(direction)
        single_step = self.jog_parameters.jog_mode() == "SingleStep"
        return self._start_motion(
            f"jog({direction!r})",
            lambda done: device.MoveJog(dotnet_direction, done),
            block and single_step,
            timeout,
        )

    def move_continuous(self, direction: str = "forward") -> Motion:
        """Move continuously until ``stop()`` (or a limit).

        Args:
            direction: 'forward' or 'reverse'.

        Returns:
            The motion. It fails with ``MotionStopped`` when stopped, and completes
            with None once the motor has stopped by itself for ``_idle_limit_s``, as
            at a limit: Kinesis has no callback for it.

        Raises:
            AxisNotHomedError: The stage must be homed first.
            ValueError: ``direction`` is neither 'forward' nor 'reverse'.
        """
        self._check_homed()
        device = self.dotnet_handle
        dotnet_direction = self._motor_direction(direction)
        motion = Motion(f"move_continuous({direction!r})")
        with self._motions_lock:
            self._motions.add(motion)
        try:
            motion.command_id = int(device.MoveContinuous(dotnet_direction))
        except Exception:
            with self._motions_lock:
                self._motions.discard(motion)
            raise
        self._end_when_idle(motion)
        return motion

    def stop(
        self, immediate: bool = False, block: bool = True, timeout: float | None = None
    ) -> None:
        """Stop the motor; pending motions fail with ``MotionStopped``.

        Args:
            immediate: Stop at once (may lose track of the position) instead
                of decelerating with the velocity profile.
            block: Wait until a profiled stop is done.
            timeout: With ``block``: raise ``TimeoutError`` after this many seconds.
        """
        device = self.dotnet_handle
        stopping = None
        if immediate:
            device.StopImmediate()
        else:
            stopping = self._start_motion(
                "stop()", device.Stop, block=False, timeout=None, track=False
            )
        self._fail_pending_motions("was stopped")
        if stopping is not None and block:
            # Kinesis calls back only if something moved; the status lags by
            # up to one polling period, so idle or disabled count after two.
            settle = 2 * self._polling_rate_ms / 1000
            idle = idle_for(settle, self)
            disabled = self._disabled_for(settle)
            self._wait_for_motion(
                stopping, timeout, lambda: disabled() or idle(), watch=False
            )

    def _shut_down_device(self, device: Any) -> None:
        # Disconnecting doesn't stop the motor: a move went on to its target after
        # close() (TST001, hardware test). A profiled stop first, waiting for it.
        try:
            if bool(device.Status.IsInMotion):
                device.Stop(_STOP_AT_CLOSE_TIMEOUT_MS)
            elif getattr(self, "_motions", None):
                # The status shows a move only one polling period after its start;
                # Stop then ends it at once (Kinesis Simulator). If the motor was
                # idle after all, Stop raises when its short wait runs out.
                with contextlib.suppress(Exception):
                    device.Stop(_STOP_PENDING_AT_CLOSE_TIMEOUT_MS)
        except Exception:
            self.log.exception("Failed to stop the motor before disconnecting")
        finally:  # also on Ctrl+C during the wait: polling stops, it disconnects
            super()._shut_down_device(device)

    def _stop_immediately(self) -> None:
        self.stop(immediate=True, block=False)
