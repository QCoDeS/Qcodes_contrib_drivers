"""QCoDeS driver for the Thorlabs BSC20x benchtop stepper motor controllers.

It uses the Thorlabs Kinesis .NET API.

API reference: Thorlabs Kinesis .NET API help (Kinesis 1.14.60), classes
``BenchtopStepperMotor`` and ``StepperMotorChannel``.

Requirements, usage and the choices the driver makes:
https://github.com/QCoDeS/Qcodes_contrib_drivers/blob/main/src/qcodes_contrib_drivers/drivers/Thorlabs/private/DotNetAPI/README.md
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from qcodes.instrument import ChannelList, ChannelTuple

from .private.DotNetAPI.DeviceManagerCLI import (
    IGenericCoreDeviceCLI,
    IGenericRackDevice,
)
from .private.DotNetAPI.GenericMotorCLI import StepperMotorStatusBits
from .private.DotNetAPI.GenericMotorCLI_AdvancedMotor import GenericAdvancedMotorCLI
from .private.DotNetAPI.GenericMotorCLI_AdvancedMotor import (
    KinesisDeviceLimitsWarning as KinesisDeviceLimitsWarning,  # for users to filter
)
from .private.DotNetAPI.kinesis_dotnet import (
    ThorlabsKinesisDotNetChannel,
    ThorlabsKinesisDotNetInstrument,
)

if TYPE_CHECKING:
    from typing import Unpack

    from .private.DotNetAPI.kinesis_dotnet import KinesisDotNetKWArgs


def channels_to_build(
    actuator_names: Sequence[str | None] | None,
    slot_count: int,
    get_channel: Callable[[int], Any],
    model: str,
) -> list[tuple[int, Any, str | None]]:
    """The channels a controller has, each as (number, .NET channel, stage name).

    ``ChannelCount`` counts slots, and ``GetChannel()`` returns null for a slot
    without a motor card.

    Raises:
        ValueError: ``actuator_names`` doesn't have one entry per slot, or names
            a stage for a slot without a motor card.
    """
    names = list(actuator_names) if actuator_names is not None else [None] * slot_count
    if len(names) != slot_count:
        raise ValueError(
            f"actuator_names has {len(names)} entries, the {model} has "
            f"{slot_count} channels"
        )
    found = []
    for number, actuator_name in enumerate(names, start=1):
        dotnet_channel = get_channel(number)
        if dotnet_channel is None:
            if actuator_name is not None:
                raise ValueError(
                    f"actuator_names gives {actuator_name!r} for channel {number}, "
                    f"but the {model} has no motor card in that slot"
                )
            continue
        found.append((number, dotnet_channel, actuator_name))
    return found


class ThorlabsBSCxxxChannel(GenericAdvancedMotorCLI, ThorlabsKinesisDotNetChannel):
    """One channel (motor) of a BSC20x benchtop stepper motor controller.

    .NET: ``StepperMotorChannel``.

    Args:
        parent: The controller.
        name: Channel name.
        dotnet_channel: The .NET channel object (``GetChannel(n)``).
        actuator_name: Stage connected to this channel, as named in Kinesis
            (case-sensitive; ``ThorlabsBSCxxx.available_stages()`` lists them). Default:
            the stage configured in Kinesis for this channel (warns if there is none).
            Writes the stage's settings to the device, so it is refused when the
            settings come from the device (see ``startup_settings_mode``).
    """

    _status_bits_type = StepperMotorStatusBits

    def __init__(
        self,
        parent: ThorlabsBSCxxx,
        name: str,
        dotnet_channel: Any,
        actuator_name: str | None = None,
    ) -> None:
        """A submodule of ``parent``; arguments as in the class docstring."""
        self._actuator_name = actuator_name
        super().__init__(parent, name, dotnet_channel)

    def _load_configuration(self) -> None:
        self._configure_stage(self._serial_number, self._actuator_name)


class ThorlabsBSCxxx(
    IGenericRackDevice, IGenericCoreDeviceCLI, ThorlabsKinesisDotNetInstrument
):
    """Thorlabs BSC20x benchtop stepper motor controller; tested with the BSC203.

    Each motor is a channel: ``channel1``, ``channel2``, ... (also in ``channels``).
    A slot without a motor card has no channel.

    .NET: ``BenchtopStepperMotor``.

    Args:
        name: Instrument name.
        serial_number: Serial number of the controller (70xxxxxx).
        actuator_names: Stage per channel, as named in Kinesis (case-sensitive;
            ``available_stages()`` lists them), e.g. ``['HDR50/M', 'HS DRV014 50mm',
            None]``; ``None`` for a channel: the stage configured in Kinesis. Default:
            the configured stage for every channel.
        startup_settings_mode: Required. Whether connecting writes the stage's
            settings to the device (all channels): 'UseConfiguredSettings' follows the
            Kinesis application's setting for this device, 'UseDeviceSettings'
            writes nothing, 'UseFileSettings' writes the stage's settings (not
            to the EEPROM). See ``KinesisDotNetKWArgs``.
        **kwargs: See ``KinesisDotNetKWArgs``: ``simulation``,
            ``polling_rate_ms``,
            ``decimal_as_float``, ``kinesis_directory``, and the
            ``Instrument`` keywords.

    Example::

        stages = ThorlabsBSCxxx(
            "stages",
            "70000001",
            actuator_names=["HDR50/M", "HS DRV014 50mm", "HS NRT100 Enc Stage 100mm"],
            startup_settings_mode="UseFileSettings",
        )
        stages.channel1.home()
        stages.channel2.position(10.0)
    """

    _kinesis_assemblies = (
        "Thorlabs.MotionControl.GenericMotorCLI",
        "Thorlabs.MotionControl.Benchtop.StepperMotorCLI",
    )
    _known_models = ("BSC203",)
    _stepper = True
    _kinesis_device_type = "70"
    _needs_startup_mode = True

    channels: ChannelTuple[ThorlabsBSCxxxChannel]
    """All channels, in order."""

    def __init__(
        self,
        name: str,
        serial_number: str,
        actuator_names: Sequence[str | None] | None = None,
        **kwargs: Unpack[KinesisDotNetKWArgs],
    ) -> None:
        """Connect to the device; arguments as in the class docstring."""
        self._actuator_names = actuator_names
        super().__init__(name, serial_number, **kwargs)

    def _create_device(self, serial_number: str) -> Any:
        from Thorlabs.MotionControl.Benchtop.StepperMotorCLI import BenchtopStepperMotor

        return BenchtopStepperMotor.CreateBenchtopStepperMotor(serial_number)

    def _add_parameters(self) -> None:
        super()._add_parameters()
        channels = ChannelList(
            self, "channels", ThorlabsBSCxxxChannel, snapshotable=False
        )
        for number, dotnet_channel, actuator_name in channels_to_build(
            self._actuator_names,
            self.channel_count(),
            self.dotnet_handle.GetChannel,
            str(self.model()),
        ):
            channel = ThorlabsBSCxxxChannel(
                self, f"channel{number}", dotnet_channel, actuator_name
            )
            self.add_submodule(f"channel{number}", channel)
            channels.append(channel)
        self.channels = self.add_submodule("channels", channels.to_channel_tuple())
