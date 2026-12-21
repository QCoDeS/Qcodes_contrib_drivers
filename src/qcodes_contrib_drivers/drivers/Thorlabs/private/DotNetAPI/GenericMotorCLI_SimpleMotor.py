"""The Kinesis simple motor: a motor with a few numbered positions.

For example, a filter flipper: 1 and 2. It's moved to a position or homed; it cannot be
stopped.

Motion: ``move_to``, ``home``, ``is_moving``, named as for the other motors;
blocking by default; with ``block=False`` they return a ``Motion`` (see
``GenericMotorCLI``).
"""

from __future__ import annotations

from typing import Any, Self, SupportsIndex, cast

from qcodes.parameters import Parameter
from qcodes.validators import Bool

from ..dotnet_integration import (
    DotNetParameter,
    dotnet_find_method,
    ints_within,
    to_dotnet,
)
from ..motion import Motion
from .GenericMotorCLI import GenericMotorCLI


class GenericSimpleMotorCLI(GenericMotorCLI):
    """A motor with numbered positions.

    .NET: ``GenericSimpleMotorCLI``.
    """

    position: DotNetParameter[int, Self]
    """Position number (0 while moving, or -1 per the help); setting it moves there.

    See ``move_to``.
    """
    wait_for_movement: Parameter[bool, Self]
    """Whether setting position waits until the move is done."""

    def _add_parameters(self) -> None:
        super()._add_parameters()
        limits = self.motor_position_limits
        self.position = self.add_parameter(
            "position",
            parameter_class=DotNetParameter,
            dotnet_property="Position",
            dotnet_setter=self._set_position,
            vals=ints_within(limits.min_value(), limits.max_value()),
            max_val_age=0,
            docstring="Position number (0 while moving in the simulator; the help "
            "says -1). Setting it moves there; it "
            "blocks until the move is done unless wait_for_movement is False (see also "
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

    def _set_position(self, position: SupportsIndex) -> None:
        self.move_to(position, block=self.wait_for_movement())

    def move_to(
        self, position: SupportsIndex, block: bool = True, timeout: float | None = None
    ) -> Motion:
        """Move to ``position``.

        Args:
            position: Target position number, e.g. 1 or 2; a numpy integer too.
            block: Wait until the move is done.
            timeout: With ``block``: raise ``TimeoutError`` after this many
                seconds (the move continues).

        Returns:
            The motion; done when the move has completed.
        """
        self.position.validate(cast(Any, position))  # numpy integers too
        device = self.dotnet_handle
        set_position = dotnet_find_method(device.GetType(), "SetPosition", 2)
        dotnet_position = to_dotnet(
            position, set_position.GetParameters()[0].ParameterType
        )
        return self._start_motion(
            f"move_to({position})",
            lambda done: device.SetPosition(dotnet_position, done),
            block,
            timeout,
        )

    def home(self, block: bool = True, timeout: float | None = None) -> Motion:
        """Home the motor.

        Args:
            block: Wait until the motion is done.
            timeout: With ``block``: raise ``TimeoutError`` after this many
                seconds (the motion continues).

        Returns:
            The motion; done when homing has completed.
        """
        device = self.dotnet_handle
        return self._start_motion("home()", device.Home, block, timeout)
