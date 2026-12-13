"""QCoDeS driver for the Thorlabs TST001 T-Cube stepper motor controller.

It uses the Thorlabs Kinesis .NET API.

API reference: Thorlabs Kinesis .NET API help (Kinesis 1.14.60), class
``TCubeStepper``.

Requirements, usage and the choices the driver makes:
https://github.com/QCoDeS/Qcodes_contrib_drivers/blob/main/src/qcodes_contrib_drivers/drivers/Thorlabs/private/DotNetAPI/README.md
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .private.DotNetAPI.GenericMotorCLI import StepperMotorStatusBits
from .private.DotNetAPI.GenericMotorCLI_AdvancedMotor import (
    KinesisDeviceLimitsWarning as KinesisDeviceLimitsWarning,  # for users to filter
)
from .private.DotNetAPI.kinesis_dotnet import ThorlabsKinesisDotNetInstrument
from .private.DotNetAPI.TCube_StepperMotorCLI import TCubeStepper

if TYPE_CHECKING:
    from typing import Unpack

    from .private.DotNetAPI.kinesis_dotnet import KinesisDotNetKWArgs


class ThorlabsTST001(TCubeStepper, ThorlabsKinesisDotNetInstrument):
    """Thorlabs TST001 T-Cube stepper motor controller.

    For the Thorlabs stages and actuators Kinesis lists for it
    (``available_stages()``), e.g. the ZST and ZFS actuators, the DRV013 and
    DRV014 drives, the NR360S rotation stage and the FW103 filter wheel. Units with
    firmware 1.0.2 report hardware revision 0, so the Kinesis application offers no
    stage for them; pass ``actuator_name`` (connecting without it warns).

    .NET: ``TCubeStepper``.

    Args:
        name: Instrument name.
        serial_number: Serial number of the TST001 (80xxxxxx).
        actuator_name: Stage or actuator connected, as named in Kinesis
            (case-sensitive; ``available_stages()`` lists them), e.g. 'ZST6(B)'.
            Sets the scaling, the units, the limits and the phase powers: a wrong
            stage scales every position and may overheat the motor. Kinesis loads
            any entry into any TST001; a ZST6 needs 'ZST6(B)' (20 % at rest, 60 %
            moving) on hardware revision 0 or 1, 'HS ZST6(B)' (5 %, 30 %) on
            revision 3. Two ZST-type motors lost steps at that entry's 0.25 mm/s
            and ran cleanly up to 0.2 mm/s (hardware test). Default: the stage
            configured in Kinesis for this device (warns if there is none).
            Writes the stage's settings to the device, so it is refused when the
            settings come from the device (see ``startup_settings_mode``).
        startup_settings_mode: Required. Whether connecting writes the stage's
            settings to the device: 'UseConfiguredSettings' follows the
            Kinesis application's setting for this device, 'UseDeviceSettings'
            writes nothing, 'UseFileSettings' writes the stage's settings (not
            to the EEPROM). See ``KinesisDotNetKWArgs``.
        **kwargs: See ``KinesisDotNetKWArgs``: ``simulation``,
            ``polling_rate_ms``, ``decimal_as_float``,
            ``kinesis_directory``, and the ``Instrument`` keywords.

    Example::

        stage = ThorlabsTST001(
            "stage",
            "80000001",
            actuator_name="ZST6(B)",
            startup_settings_mode="UseFileSettings",
        )
        stage.home()
        stage.position(2.0)
    """

    _kinesis_assemblies = (
        "Thorlabs.MotionControl.GenericMotorCLI",
        "Thorlabs.MotionControl.TCube.StepperMotorCLI",
    )
    _known_models = ("TST001",)
    _stepper = True
    _kinesis_device_type = "80"
    _status_bits_type = StepperMotorStatusBits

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
        from Thorlabs.MotionControl.TCube.StepperMotorCLI import (
            TCubeStepper as DotNetTCubeStepper,
        )

        return DotNetTCubeStepper.CreateTCubeStepper(serial_number)

    def _load_configuration(self) -> None:
        self._configure_stage(self._serial_number, self._actuator_name)

    def _no_stage_advice(self) -> str | None:
        """For firmware that reports hardware version 0 (hardware test)."""
        if int(self._device_info.HardwareVersion) != 0:
            return None
        return (
            f"Firmware {self._device_info.FirmwareVersion} reports hardware "
            f"version 0, so the Kinesis application offers no actuator for it. "
            f"Pass actuator_name, e.g. 'ZST6(B)', with "
            f"startup_settings_mode='UseFileSettings'; or update the firmware with "
            f"Thorlabs' updater (on another unit, firmware 1.3.0 then reported "
            f"version 1)."
        )
