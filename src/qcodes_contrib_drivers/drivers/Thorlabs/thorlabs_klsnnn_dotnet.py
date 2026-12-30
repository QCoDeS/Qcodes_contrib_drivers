"""QCoDeS driver for the Thorlabs KLS K-Cube laser sources, such as the KLS1550.

It uses the Thorlabs Kinesis .NET API.

API reference: Thorlabs Kinesis .NET API help (Kinesis 1.14.60), class
``KCubeLaserSource``.

Requirements, usage and the choices the driver makes:
https://github.com/QCoDeS/Qcodes_contrib_drivers/blob/main/src/qcodes_contrib_drivers/drivers/Thorlabs/private/DotNetAPI/README.md
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .private.DotNetAPI.KCube_LaserSourceCLI import KCubeLaserSource
from .private.DotNetAPI.kinesis_dotnet import ThorlabsKinesisDotNetInstrument

if TYPE_CHECKING:
    from typing import Unpack

    from .private.DotNetAPI.kinesis_dotnet import KinesisDotNetKWArgs


class ThorlabsKLSnnn(KCubeLaserSource, ThorlabsKinesisDotNetInstrument):
    """Thorlabs KLS K-Cube laser source.

    .NET: ``KCubeLaserSource``.

    Args:
        name: Instrument name.
        serial_number: Serial number of the laser source (56xxxxxx).
        **kwargs: See ``KinesisDotNetKWArgs``: ``simulation``,
            ``polling_rate_ms``, ``decimal_as_float``, ``kinesis_directory``,
            and the ``Instrument`` keywords. ``startup_settings_mode`` has no
            effect: the driver loads no configuration.

    Example::

        laser = ThorlabsKLSnnn("laser", "56000001")
        laser.power_setpoint(1.5)     # mW
        laser.output_enabled(True)
        laser.power()                 # measured power, mW
    """

    _kinesis_assemblies = ("Thorlabs.MotionControl.KCube.LaserSourceCLI",)
    _known_models = ("KLSnnn",)

    def __init__(
        self,
        name: str,
        serial_number: str,
        **kwargs: Unpack[KinesisDotNetKWArgs],
    ) -> None:
        """Connect to the device; arguments as in the class docstring."""
        super().__init__(name, serial_number, **kwargs)

    def _create_device(self, serial_number: str) -> Any:
        from Thorlabs.MotionControl.KCube.LaserSourceCLI import (
            KCubeLaserSource as DotNetKCubeLaserSource,
        )

        return DotNetKCubeLaserSource.CreateKCubeLaserSource(serial_number)
