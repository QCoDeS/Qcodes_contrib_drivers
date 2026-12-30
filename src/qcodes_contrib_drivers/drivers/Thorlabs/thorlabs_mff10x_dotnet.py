"""QCoDeS driver for the Thorlabs MFF10x motorized filter flip mounts.

It uses the Thorlabs Kinesis .NET API.

API reference: Thorlabs Kinesis .NET API help (Kinesis 1.14.60), class
``FilterFlipper``.

Requirements, usage and the choices the driver makes:
https://github.com/QCoDeS/Qcodes_contrib_drivers/blob/main/src/qcodes_contrib_drivers/drivers/Thorlabs/private/DotNetAPI/README.md
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .private.DotNetAPI.FilterFlipperCLI import FilterFlipper
from .private.DotNetAPI.GenericMotorCLI import DCMotorStatusBits
from .private.DotNetAPI.kinesis_dotnet import ThorlabsKinesisDotNetInstrument

if TYPE_CHECKING:
    from typing import Unpack

    from .private.DotNetAPI.kinesis_dotnet import KinesisDotNetKWArgs


class ThorlabsMFF10x(FilterFlipper, ThorlabsKinesisDotNetInstrument):
    """Thorlabs MFF10x motorized filter flip mount (positions 1 and 2).

    .NET: ``FilterFlipper``.

    Args:
        name: Instrument name.
        serial_number: Serial number of the flipper (37xxxxxx).
        **kwargs: See ``KinesisDotNetKWArgs``: ``simulation``,
            ``polling_rate_ms``, ``decimal_as_float``, ``kinesis_directory``,
            and the ``Instrument`` keywords. ``startup_settings_mode`` has no
            effect: the driver loads no configuration.

    Example::

        flipper = ThorlabsMFF10x("flipper", "37000001")
        flipper.position(2)                          # flips, waits
        flipper.move_to(1, block=False)              # returns at once
    """

    _kinesis_assemblies = ("Thorlabs.MotionControl.FilterFlipperCLI",)
    _known_models = ("MFF101", "MFF002")
    _status_bits_type = DCMotorStatusBits

    def __init__(
        self,
        name: str,
        serial_number: str,
        **kwargs: Unpack[KinesisDotNetKWArgs],
    ) -> None:
        """Connect to the device; arguments as in the class docstring."""
        super().__init__(name, serial_number, **kwargs)

    def _create_device(self, serial_number: str) -> Any:
        from Thorlabs.MotionControl.FilterFlipperCLI import (
            FilterFlipper as DotNetFilterFlipper,
        )

        return DotNetFilterFlipper.CreateFilterFlipper(serial_number)
