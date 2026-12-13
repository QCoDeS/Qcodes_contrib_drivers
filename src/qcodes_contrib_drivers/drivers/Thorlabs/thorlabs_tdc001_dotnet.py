"""QCoDeS driver for the Thorlabs TDC001 T-Cube DC servo motor controller.

It uses the Thorlabs Kinesis .NET API.

API reference: Thorlabs Kinesis .NET API help (Kinesis 1.14.60), class
``TCubeDCServo``.

Requirements, usage and the choices the driver makes:
https://github.com/QCoDeS/Qcodes_contrib_drivers/blob/main/src/qcodes_contrib_drivers/drivers/Thorlabs/private/DotNetAPI/README.md
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .private.DotNetAPI.GenericMotorCLI import DCMotorStatusBits
from .private.DotNetAPI.GenericMotorCLI_AdvancedMotor import (
    KinesisDeviceLimitsWarning as KinesisDeviceLimitsWarning,  # for users to filter
)
from .private.DotNetAPI.kinesis_dotnet import ThorlabsKinesisDotNetInstrument
from .private.DotNetAPI.TCube_DCServoCLI import TCubeDCServo

if TYPE_CHECKING:
    from typing import Unpack

    from .private.DotNetAPI.kinesis_dotnet import KinesisDotNetKWArgs


class ThorlabsTDC001(TCubeDCServo, ThorlabsKinesisDotNetInstrument):
    """Thorlabs TDC001 T-Cube DC servo motor controller.

    .NET: ``TCubeDCServo``.

    Args:
        name: Instrument name.
        serial_number: Serial number of the TDC001 (83xxxxxx).
        actuator_name: Stage or actuator connected, as named in Kinesis (case-sensitive;
            ``available_stages()`` lists them), e.g. 'MTS50', 'Z625(B)'. Sets the
            scaling from encoder counts to mm or degrees, the units and the limits: a
            wrong stage scales every position. Default: the stage configured in Kinesis
            for this device (warns if there is none). Writes the stage's settings to the
            device, so it is refused when the settings come from the device (see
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

        stage = ThorlabsTDC001(
            "stage",
            "83000001",
            actuator_name="CR1-Z6",
            startup_settings_mode="UseFileSettings",
        )
        stage.home()
        stage.position(5.0)
    """

    _kinesis_assemblies = (
        "Thorlabs.MotionControl.GenericMotorCLI",
        "Thorlabs.MotionControl.TCube.DCServoCLI",
    )
    _known_models = ("TDC001",)
    _kinesis_device_type = "83"
    _status_bits_type = DCMotorStatusBits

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
        from Thorlabs.MotionControl.TCube.DCServoCLI import (
            TCubeDCServo as DotNetTCubeDCServo,
        )

        return DotNetTCubeDCServo.CreateTCubeDCServo(serial_number)

    def _load_configuration(self) -> None:
        self._configure_stage(self._serial_number, self._actuator_name)
