"""Settings objects of a Kinesis motor, and DC servo control-loop settings.

The settings objects are .NET ``GenericMotorCLI.ControlParameters``; the control-loop
settings are an interface.

Each settings object is read with its ``Get…Params()`` method (a copy),
modified, and written back with ``Set…Params()`` on every set. Units come
from the stage's ``advanced_motor_limits``.

Velocities and accelerations of moves, jogs and homing must be above 0: Kinesis
refuses 0 when it's set, with ``DeviceException`` "Move using invalid velocity
requested" (Kinesis Simulator, Kinesis 1.14.60), although the help names
``InvalidVelocityException`` at the move. The minimum velocity may be 0.

The move profile is bounded by ``advanced_motor_limits``' maxima, which are the
device's own velocity and acceleration when Kinesis didn't load the stage's limits.
Jogs and homing hold their own values, often above the move profile's (the
K10CR1's jog velocity 15 °/s against 10 °/s for moves), so they're bounded only by
limits Kinesis loaded from the stage.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Self

from qcodes.validators import Ints

from ..dotnet_integration import (
    DotNetObjectModule,
    DotNetParameter,
    decimal_numbers_within,
    positive_decimal_numbers_up_to,
    to_dotnet_decimal,
)
from .kinesis_dotnet import KinesisDotNetDevice

if TYPE_CHECKING:
    from collections.abc import Callable

    from .GenericMotorCLI_AdvancedMotor import (
        AdvancedMotorLimits,
        GenericAdvancedMotorCLI,
    )


class IDCPIDParameters(KinesisDotNetDevice):
    """Control-loop (PID) settings of DC servo motors.

    Not bound yet: ``GetDCPIDParams()``, ``SetDCPIDParams()``, ``RequestDCPIDParams()``.

    .NET: ``IDCPIDParameters``.
    """

    _dotnet_interface = "IDCPIDParameters"


class _DotNetSettingsModule(DotNetObjectModule):
    """A settings object of the motor.

    It's read with the .NET method ``dotnet_read_method`` (a copy) and written back with
    ``dotnet_write_method``.
    """

    def __init__(
        self,
        parent: GenericAdvancedMotorCLI,
        name: str,
        dotnet_read_method: str,
        dotnet_write_method: str,
    ) -> None:
        super().__init__(
            parent,
            name,
            dotnet_read_object=lambda: getattr(
                parent.dotnet_handle, dotnet_read_method
            )(),
            dotnet_write_object=lambda settings: getattr(
                parent.dotnet_handle, dotnet_write_method
            )(settings),
        )
        self._limits: AdvancedMotorLimits = parent.advanced_motor_limits


class VelocityParameters(_DotNetSettingsModule):
    """Velocity profile of moves.

    .NET: ``VelocityParameters`` (``GetVelocityParams()`` / ``SetVelocityParams()``).
    """

    def __init__(
        self, parent: GenericAdvancedMotorCLI, name: str = "velocity_parameters"
    ) -> None:
        """The submodule ``name`` of ``parent``."""
        super().__init__(parent, name, "GetVelocityParams", "SetVelocityParams")
        limits = self._limits
        self.acceleration: DotNetParameter[float, Self] = self.add_parameter(
            "acceleration",
            parameter_class=DotNetParameter,
            dotnet_property="Acceleration",
            unit=limits.acceleration_units(),
            vals=positive_decimal_numbers_up_to(limits.acceleration_maximum()),
            docstring="Acceleration of moves.",
        )
        """Acceleration of moves."""
        self.max_velocity: DotNetParameter[float, Self] = self.add_parameter(
            "max_velocity",
            parameter_class=DotNetParameter,
            dotnet_property="MaxVelocity",
            unit=limits.velocity_units(),
            vals=positive_decimal_numbers_up_to(limits.velocity_maximum()),
            docstring="Velocity of moves (top of the velocity profile).",
        )
        """Velocity of moves (top of the velocity profile)."""
        self.min_velocity: DotNetParameter[float, Self] = self.add_parameter(
            "min_velocity",
            parameter_class=DotNetParameter,
            dotnet_property="MinVelocity",
            unit=limits.velocity_units(),
            vals=decimal_numbers_within(0, limits.velocity_maximum() or 0),
            docstring="Start velocity of moves.",
        )
        """Start velocity of moves."""


class JogParameters(_DotNetSettingsModule):
    """Jog settings, with the velocity profile of jogs.

    .NET: ``JogParameters`` (``GetJogParams()`` / ``SetJogParams()``); the profile
    is its nested ``VelocityParams``, changed in place and written back with the
    jog settings.
    """

    def __init__(
        self, parent: GenericAdvancedMotorCLI, name: str = "jog_parameters"
    ) -> None:
        """The submodule ``name`` of ``parent``."""
        super().__init__(parent, name, "GetJogParams", "SetJogParams")
        self.jog_mode: DotNetParameter[str, Self] = self.add_parameter(
            "jog_mode",
            parameter_class=DotNetParameter,
            dotnet_property="JogMode",
            # The .NET enum JogModes defines 1 to 3; the Kinesis C API's MOT_JogModes
            # names 0 MOT_JogModeUndefined, which the simulated K10CR1 and BSC203
            # report (Kinesis Simulator, Kinesis 1.14.60).
            dotnet_undefined_values={"Undefined": 0},
            docstring="'SingleStep' (one step_size per jog) or a continuous mode; "
            "'Undefined' (read only) if the device has none set.",
        )
        """'SingleStep' (one step_size per jog) or a continuous mode; 'Undefined'
        (read only) if the device has none set."""
        self.stop_mode: DotNetParameter[str, Self] = self.add_parameter(
            "stop_mode",
            parameter_class=DotNetParameter,
            dotnet_property="StopMode",
            docstring="How a jog stops: 'Immediate' or 'Profiled'.",
        )
        """How a jog stops, 'Immediate' or 'Profiled'."""
        self.step_size: DotNetParameter[float, Self] = self.add_parameter(
            "step_size",
            parameter_class=DotNetParameter,
            dotnet_property="StepSize",
            unit=self._limits.length_units(),
            docstring="Distance of a single-step jog.",
        )
        """Distance of a single-step jog."""
        limits = self._limits
        self.max_velocity: DotNetParameter[float, Self] = self.add_parameter(
            "max_velocity",
            parameter_class=DotNetParameter,
            dotnet_read_object=lambda: (
                parent.dotnet_handle.GetJogParams().VelocityParams
            ),
            dotnet_property="MaxVelocity",
            dotnet_setter=self._jog_velocity_setter(parent, "MaxVelocity"),
            unit=limits.velocity_units(),
            vals=positive_decimal_numbers_up_to(parent._stage_maximum("Velocity")),
            docstring="Velocity of jogs (top of the velocity profile).",
        )
        """Velocity of jogs (top of the velocity profile)."""
        self.acceleration: DotNetParameter[float, Self] = self.add_parameter(
            "acceleration",
            parameter_class=DotNetParameter,
            dotnet_read_object=lambda: (
                parent.dotnet_handle.GetJogParams().VelocityParams
            ),
            dotnet_property="Acceleration",
            dotnet_setter=self._jog_velocity_setter(parent, "Acceleration"),
            unit=limits.acceleration_units(),
            vals=positive_decimal_numbers_up_to(parent._stage_maximum("Acceleration")),
            docstring="Acceleration of jogs.",
        )
        """Acceleration of jogs."""

    @staticmethod
    def _jog_velocity_setter(
        parent: GenericAdvancedMotorCLI, member: str
    ) -> Callable[[Any], None]:
        """Write ``member`` of the nested ``VelocityParams``, then the jog settings."""

        def write(value: Any) -> None:
            jog = parent.dotnet_handle.GetJogParams()
            setattr(jog.VelocityParams, member, to_dotnet_decimal(value))
            parent.dotnet_handle.SetJogParams(jog)

        return write


class HomeParameters(_DotNetSettingsModule):
    """Homing settings.

    .NET: ``HomeParameters`` (``GetHomingParams()`` / ``SetHomingParams()``).
    """

    def __init__(
        self, parent: GenericAdvancedMotorCLI, name: str = "home_parameters"
    ) -> None:
        """The submodule ``name`` of ``parent``."""
        super().__init__(parent, name, "GetHomingParams", "SetHomingParams")
        limits = self._limits
        self.direction: DotNetParameter[str, Self] = self.add_parameter(
            "direction",
            parameter_class=DotNetParameter,
            dotnet_property="Direction",
            docstring="Direction to travel to find the home position.",
        )
        """Direction to travel to find the home position."""
        self.limit_switch: DotNetParameter[str, Self] = self.add_parameter(
            "limit_switch",
            parameter_class=DotNetParameter,
            dotnet_property="LimitSwitch",
            docstring="Limit switch used for homing.",
        )
        """Limit switch used for homing."""
        self.offset_distance: DotNetParameter[float, Self] = self.add_parameter(
            "offset_distance",
            parameter_class=DotNetParameter,
            dotnet_property="OffsetDistance",
            unit=limits.length_units(),
            docstring="Distance from the limit switch to the home position.",
        )
        """Distance from the limit switch to the home position."""
        self.velocity: DotNetParameter[float, Self] = self.add_parameter(
            "velocity",
            parameter_class=DotNetParameter,
            dotnet_property="Velocity",
            unit=limits.velocity_units(),
            vals=positive_decimal_numbers_up_to(parent._stage_maximum("Velocity")),
            docstring="Homing velocity.",
        )
        """Homing velocity."""


class LimitSwitchParameters(_DotNetSettingsModule):
    """Limit switch settings.

    .NET: ``LimitSwitchParameters`` (``GetLimitSwitchParams()`` /
    ``SetLimitSwitchParams()``).
    """

    def __init__(
        self, parent: GenericAdvancedMotorCLI, name: str = "limit_switch_parameters"
    ) -> None:
        """The submodule ``name`` of ``parent``."""
        super().__init__(parent, name, "GetLimitSwitchParams", "SetLimitSwitchParams")
        length_units = self._limits.length_units()
        self.clockwise_hardware_limit: DotNetParameter[str, Self] = self.add_parameter(
            "clockwise_hardware_limit",
            parameter_class=DotNetParameter,
            dotnet_property="ClockwiseHardwareLimit",
            docstring="Action of the clockwise hardware limit switch.",
        )
        """Action of the clockwise hardware limit switch."""
        self.anticlockwise_hardware_limit: DotNetParameter[str, Self] = (
            self.add_parameter(
                "anticlockwise_hardware_limit",
                parameter_class=DotNetParameter,
                dotnet_property="AnticlockwiseHardwareLimit",
                docstring="Action of the anticlockwise hardware limit switch.",
            )
        )
        """Action of the anticlockwise hardware limit switch."""
        self.soft_limit_modes: DotNetParameter[str, Self] = self.add_parameter(
            "soft_limit_modes",
            parameter_class=DotNetParameter,
            dotnet_property="SoftLimitModes",
            docstring="Action of the software limits.",
        )
        """Action of the software limits."""
        self.clockwise_position: DotNetParameter[float, Self] = self.add_parameter(
            "clockwise_position",
            parameter_class=DotNetParameter,
            dotnet_property="ClockwisePosition",
            unit=length_units,
            docstring="Clockwise software limit.",
        )
        """Clockwise software limit."""
        self.anticlockwise_position: DotNetParameter[float, Self] = self.add_parameter(
            "anticlockwise_position",
            parameter_class=DotNetParameter,
            dotnet_property="AnticlockwisePosition",
            unit=length_units,
            docstring="Anticlockwise software limit.",
        )
        """Anticlockwise software limit."""


class PowerParameters(_DotNetSettingsModule):
    """Phase powers of a stepper motor, at rest and while moving.

    In percent of the controller's full power. Too high a value overheats a small
    motor: for the ZST actuators Thorlabs sets 60 % while moving, at most 80 %
    (TST001 user guide, 'Phase Powers'); Kinesis' defaults for the ZST6 are 20 % at
    rest and 60 % while moving.

    .NET: ``PowerParameters`` (``GetPowerParams()`` / ``SetPowerParams()``).
    """

    def __init__(
        self, parent: GenericAdvancedMotorCLI, name: str = "power_parameters"
    ) -> None:
        """The submodule ``name`` of ``parent``."""
        super().__init__(parent, name, "GetPowerParams", "SetPowerParams")
        self.rest_percentage: DotNetParameter[int, Self] = self.add_parameter(
            "rest_percentage",
            parameter_class=DotNetParameter,
            dotnet_property="RestPercentage",
            unit="%",
            vals=Ints(0, 100),
            docstring="Phase power while the motor stands still, in percent of full "
            "power. It heats a motor that stands still.",
        )
        """Phase power at rest, in percent of full power."""
        self.move_percentage: DotNetParameter[int, Self] = self.add_parameter(
            "move_percentage",
            parameter_class=DotNetParameter,
            dotnet_property="MovePercentage",
            unit="%",
            vals=Ints(0, 100),
            docstring="Phase power while the motor moves, in percent of full power.",
        )
        """Phase power while moving, in percent of full power."""
