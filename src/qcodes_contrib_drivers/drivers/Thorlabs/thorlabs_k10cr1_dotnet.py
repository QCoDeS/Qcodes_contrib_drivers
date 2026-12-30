"""QCoDeS driver for the Thorlabs K10CR1 motorized rotation mount.

It uses the Thorlabs Kinesis .NET API.

API reference: Thorlabs Kinesis .NET API help (Kinesis 1.14.60), class
``CageRotator``.

Requirements, usage and the choices the driver makes:
https://github.com/QCoDeS/Qcodes_contrib_drivers/blob/main/src/qcodes_contrib_drivers/drivers/Thorlabs/private/DotNetAPI/README.md
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .private.DotNetAPI.GenericMotorCLI_AdvancedMotor import (
    KinesisDeviceLimitsWarning as KinesisDeviceLimitsWarning,  # for users to filter
)
from .private.DotNetAPI.IntegratedStepperMotorsCLI import CageRotator
from .private.DotNetAPI.kinesis_dotnet import ThorlabsKinesisDotNetInstrument

if TYPE_CHECKING:
    from typing import Unpack

    from .private.DotNetAPI.kinesis_dotnet import KinesisDotNetKWArgs


class ThorlabsK10CR1(CageRotator, ThorlabsKinesisDotNetInstrument):
    """Thorlabs K10CR1 motorized rotation mount (positions in degrees).

    .NET: ``CageRotator``.

    Args:
        name: Instrument name.
        serial_number: Serial number of the K10CR1 (55xxxxxx).
        actuator_name: Kinesis stage name: 'K10CR1 Rotation Stage' or
            'K10CR1/M Rotation Stage' (metric mounting threads). Default: the
            stage set in the Kinesis application for this device, else
            'K10CR1 Rotation Stage' when the settings come from the PC (see
            ``startup_settings_mode``).
        startup_settings_mode: Required. Whether connecting writes the stage's
            settings to the device: 'UseConfiguredSettings' follows the
            Kinesis application's setting for this device, 'UseDeviceSettings'
            writes nothing, 'UseFileSettings' writes the stage's settings (not
            to the EEPROM). See ``KinesisDotNetKWArgs``.
        **kwargs: See ``KinesisDotNetKWArgs``: ``simulation``,
            ``polling_rate_ms``, ``decimal_as_float``,
            ``kinesis_directory``, and the ``Instrument`` keywords.

    Example::

        mount = ThorlabsK10CR1(
            "mount", "55000001", startup_settings_mode="UseConfiguredSettings"
        )
        mount.home()
        mount.position(45)
    """

    _kinesis_assemblies = (
        "Thorlabs.MotionControl.GenericMotorCLI",
        "Thorlabs.MotionControl.IntegratedStepperMotorsCLI",
    )
    _known_models = ("K10CR1",)
    _stepper = True
    _kinesis_device_type = "55"
    _integrated_stage_name = "K10CR1 Rotation Stage"

    def __init__(
        self,
        name: str,
        serial_number: str,
        actuator_name: str | None = None,
        **kwargs: Unpack[KinesisDotNetKWArgs],
    ) -> None:
        """Connect to the device; arguments as in the class docstring."""
        self._actuator_name = actuator_name
        super().__init__(name, serial_number, **kwargs)

    def _create_device(self, serial_number: str) -> Any:
        from Thorlabs.MotionControl.IntegratedStepperMotorsCLI import (
            CageRotator as DotNetCageRotator,
        )

        return DotNetCageRotator.CreateCageRotator(serial_number)

    def _load_configuration(self) -> None:
        self._configure_stage(self._serial_number, self._actuator_name)
