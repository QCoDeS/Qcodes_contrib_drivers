"""Core of the Thorlabs Kinesis .NET drivers.

Loading the Kinesis assemblies, simulation, and connecting, starting, identifying and
closing devices and their channels.

The parameters are bound to the .NET API with ``..dotnet_integration``; the
classes in the other modules of this folder mirror the Kinesis .NET classes
and interfaces and add them.
"""

from __future__ import annotations

import atexit
import contextlib
import difflib
import os
import struct
import sys
import threading
import warnings
import weakref
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Literal, NotRequired, Self
from xml.etree import ElementTree

import qcodes
from qcodes.instrument import Instrument, InstrumentBaseKWArgs, InstrumentChannel
from qcodes.parameters import Parameter

from ..dotnet_integration import dotnet_enum_mapping, load_pythonnet

if TYPE_CHECKING:
    from typing import Unpack

    from qcodes.instrument import InstrumentBase as _InstrumentBase
else:
    _InstrumentBase = object  # the mixin is combined with an instrument or channel

# os.path keeps these str, as pythonnet and sys.path take them; the variable is
# Windows' own spelling.
DEFAULT_KINESIS_DIRECTORY = os.path.join(  # noqa: PTH118
    os.environ.get("ProgramFiles", r"C:\Program Files"),  # noqa: SIM112
    "Thorlabs",
    "Kinesis",
)

# The Kinesis simulation is per process: initialized for the first simulated
# instrument, uninitialized when the last one closes.
_simulation_lock = threading.Lock()
_simulation_users = 0


StartupMode = Literal["UseConfiguredSettings", "UseDeviceSettings", "UseFileSettings"]
"""The values of ``startup_settings_mode``."""


class KinesisDotNetKWArgs(InstrumentBaseKWArgs):
    """Keyword arguments of the Thorlabs Kinesis .NET instruments.

    Drivers take ``**kwargs: Unpack[KinesisDotNetKWArgs]`` and forward them.
    """

    simulation: NotRequired[bool]
    """
    Connect to a device of the Kinesis Simulator, which must be running.
    Default False.
    """
    polling_rate_ms: NotRequired[int]
    """How often Kinesis polls the device status, in ms. Default 250."""
    startup_settings_mode: NotRequired[StartupMode]
    """
    Where Kinesis takes the device parameters from when connecting (.NET
    ``DeviceConfiguration.DeviceSettingsUseOptionType``):

    * ``'UseDeviceSettings'``: the parameters in the device ("Use Device
      Parameters" in the Kinesis application). Connecting writes nothing; the
      stage is the one set in the Kinesis application, and ``actuator_name``
      is refused.
    * ``'UseFileSettings'``: the settings file on the PC ("Use Stored
      Settings"): the settings of the stage (``actuator_name``, else the one set
      in the Kinesis application), which connecting writes to the device's
      working memory, not its EEPROM, as the Kinesis application does.
    * ``'UseConfiguredSettings'``: whichever of the two is chosen for this
      device in the Kinesis application (File, Options, Device Options,
      Settings preference).

    Required by the drivers that load a motor configuration when connecting
    (no default: it decides whether connecting writes to the device).
    """
    decimal_as_float: NotRequired[bool]
    """
    Return .NET ``Decimal`` values as ``float`` (default). False returns
    ``decimal.Decimal``, which qcodes datasets and sweeps (``dond``) do not
    accept.
    """
    kinesis_directory: NotRequired[str | None]
    """
    Kinesis installation directory (assemblies and stage database). Default
    ``C:\\Program Files\\Thorlabs\\Kinesis``.
    """


def missing_startup_mode_message(driver: str) -> str:
    """Why ``startup_settings_mode`` is needed, and its choices."""
    return (
        f"{driver} needs startup_settings_mode, which decides whether connecting "
        f"writes the stage's settings to the device: 'UseConfiguredSettings' does "
        f"what the Kinesis application is set to do for this device (File, "
        f"Options, Device Options, Settings preference); 'UseDeviceSettings' keeps "
        f"the device's own parameters and writes nothing; 'UseFileSettings' writes "
        f"the stage's settings (actuator_name, else the stage set in the Kinesis "
        f"application) to the device's working memory, not its EEPROM."
    )


def load_kinesis_assemblies(directory: str | None, assemblies: tuple[str, ...]) -> None:
    """Load Kinesis .NET assemblies by name.

    The name is the file's without ``.dll``, such as
    ``'Thorlabs.MotionControl.DeviceManagerCLI'``.

    Raises:
        FileNotFoundError: An assembly is missing (Kinesis not installed, or
            installed elsewhere: pass ``kinesis_directory``).
    """
    clr = load_pythonnet()
    directory = directory or DEFAULT_KINESIS_DIRECTORY
    paths = [
        os.path.join(directory, assembly + ".dll")  # noqa: PTH118  # str for pythonnet
        for assembly in assemblies
    ]
    for path in paths:
        if not os.path.isfile(path):  # noqa: PTH113  # path is a str
            raise FileNotFoundError(
                f"Kinesis assembly not found: {path}. Is Kinesis installed there? "
                f"Otherwise pass kinesis_directory. Python and Kinesis need the same "
                f"bitness: {8 * struct.calcsize('P')}-bit Python needs the "
                f"{8 * struct.calcsize('P')}-bit Kinesis (the 32-bit one installs to "
                f"Program Files (x86))."
            )
    if directory not in sys.path:
        sys.path.append(directory)  # dependencies of the assemblies are found here
    for path in paths:
        clr.AddReference(path)


def stage_names(directory: str | None, device_type_id: str) -> list[str]:
    """Stage names Kinesis offers for a device type; empty if not found.

    The device type is the first two digits of the serial number, e.g. '27' for the
    KDC101. The names come from Kinesis' stage database ``ThorlabsDefaultSettings.xml``.
    """
    path = os.path.join(  # noqa: PTH118  # as the directory above
        directory or DEFAULT_KINESIS_DIRECTORY, "ThorlabsDefaultSettings.xml"
    )
    try:
        root = ElementTree.parse(path).getroot()
    except (OSError, ElementTree.ParseError):
        return []
    names: list[str] = []
    for device_type in root.iter("DeviceType"):
        if device_type.get("ID") == device_type_id:
            names += [
                entry.get("Name", "").strip()
                for entry in device_type.iter("DeviceSettingsType")
            ]
    return [name for name in names if name]


@dataclass(frozen=True)
class KinesisStage:
    """A stage Kinesis offers for a device type, from ``ThorlabsDefaultSettings.xml``.

    Values the stage's entry doesn't set are ``None``. Kinesis loads any entry into
    a device of the type, whatever its hardware revision.
    """

    name: str
    """The name ``actuator_name`` takes (case-sensitive)."""
    part_number: str | None
    hardware_revisions: tuple[int, ...]
    """The controller revisions the entry is meant for; empty if it names none.

    A list in the database, such as "3,4" on many of the BSC's entries."""
    legacy: bool
    """Listed by the Kinesis application only with legacy actuators shown."""
    max_position: float | None
    """Travel, from 0 (mm or degrees)."""
    max_velocity: float | None
    max_acceleration: float | None
    move_power: int | None
    """Stepper phase power while moving, in percent."""
    rest_power: int | None
    """Stepper phase power at rest, in percent."""


def _number(definition: ElementTree.Element | None, tag: str) -> float | None:
    if definition is None:
        return None
    element = next(definition.iter(tag), None)
    try:
        return float(element.text) if element is not None and element.text else None
    except ValueError:
        return None


def _revisions(text: str | None) -> tuple[int, ...]:
    """The hardware revisions an entry names, such as "3,4".

    Text that isn't a number is left out.
    """
    parts = (part.strip() for part in (text or "").split(","))
    return tuple(int(part) for part in parts if part.isdigit())


def kinesis_stages(
    directory: str | None, device_type_id: str, stepper: bool = True
) -> list[KinesisStage]:
    """The stages Kinesis offers for a device type, with their main settings.

    The device type is the first two digits of the serial number, e.g. '80' for the
    TST001. Empty if Kinesis' stage database can't be read. Without ``stepper``, the
    phase powers are None: the database has them for DC servo entries too, where
    they mean nothing.
    """
    path = os.path.join(  # noqa: PTH118  # as in stage_names
        directory or DEFAULT_KINESIS_DIRECTORY, "ThorlabsDefaultSettings.xml"
    )
    try:
        root = ElementTree.parse(path).getroot()
    except (OSError, ElementTree.ParseError):
        return []
    definitions = {
        element.get("Name", ""): element
        for element in root.iter("DeviceSettingsDefinition")
    }
    stages = []
    for device_type in root.iter("DeviceType"):
        if device_type.get("ID") != device_type_id:
            continue
        for entry in device_type.iter("DeviceSettingsType"):
            name = entry.get("Name", "").strip()
            if not name:
                continue
            definition = definitions.get(entry.get("Settings") or name)
            move, rest = (
                _number(definition, tag) if stepper else None
                for tag in ("MoveFactor", "RestFactor")
            )
            stages.append(
                KinesisStage(
                    name=name,
                    part_number=entry.get("PartNumber"),
                    hardware_revisions=_revisions(entry.get("HardwareRevision")),
                    legacy=entry.get("Legacy", "").lower() == "true",
                    max_position=_number(definition, "MaxPos"),
                    max_velocity=_number(definition, "MaxVel"),
                    max_acceleration=_number(definition, "MaxAccn"),
                    move_power=None if move is None else int(move),
                    rest_power=None if rest is None else int(rest),
                )
            )
    return stages


def close_stage_names(
    directory: str | None, device_type_id: str, name: str
) -> list[str]:
    """Known stage names close to ``name`` (case-insensitive), for error messages."""
    names = stage_names(directory, device_type_id)
    by_lower = {known.lower(): known for known in names}
    return [
        by_lower[match]
        for match in difflib.get_close_matches(name.lower(), by_lower, n=3)
    ]


def connect_hint(
    serial_number: str,
    listed: list[str],
    prefixes: list[int],
    driver: str,
    simulation: bool = False,
) -> str | None:
    """Why connecting to ``serial_number`` failed, if Kinesis' lists tell.

    Args:
        serial_number: The serial number the driver connected to.
        listed: The serial numbers ``DeviceManagerCLI.GetDeviceList()`` lists.
        prefixes: The device class's ``DevicePrefix…`` values, the device type in
            the first two digits of a serial number.
        driver: The driver's class name.
        simulation: Whether the driver connected to the Kinesis Simulator.

    Returns:
        The hint, or ``None`` if neither list explains the failure.
    """
    if serial_number not in listed:
        found = (
            f"Kinesis lists no {'simulated ' if simulation else ''}device "
            f"{serial_number} (listed: {', '.join(listed) or 'none'})."
        )
        if simulation:
            return (
                f"{found} Is the Kinesis Simulator running, with this device "
                f"added, and is the serial number right?"
            )
        return (
            f"{found} Is it connected and powered on, and is the serial number "
            f"right? A device of the Kinesis Simulator needs simulation=True."
        )
    if prefixes and not any(serial_number.startswith(str(p)) for p in prefixes):
        return (
            f"Device {serial_number} is listed, but {driver} expects serial "
            f"numbers starting with {' or '.join(str(p) for p in prefixes)}: "
            f"it's usually another device type, which needs its own driver."
        )
    return None


_WARNING_SKIPS = (
    str(Path(__file__).parents[2]),  # the vendor folder
    str(Path(qcodes.__file__).parent),
)
"""Code whose frames a connect-time warning skips, to point at the caller."""


def warn_at_caller(message: str, category: type[Warning] = UserWarning) -> None:
    """Warn at the first frame outside these drivers and qcodes.

    That's the user's line that creates the instrument, however deep in the
    driver the warning is raised; a ``stacklevel`` would count frames.
    """
    warnings.warn(message, category, skip_file_prefixes=_WARNING_SKIPS)


_open_devices: dict[tuple[bool, str], str] = {}
"""The devices open in this process, (simulated, serial number) -> instrument."""
_open_devices_lock = threading.Lock()


def _claim_device(simulation: bool, serial_number: str, name: str) -> None:
    """Register a device as open, or refuse one that is open already.

    A second .NET object's ``Connect`` to a device that is connected fails, and
    afterwards Kinesis no longer updates the first connection's position (Kinesis
    Simulator, Kinesis 1.14.60). So a second instrument is refused before it
    reaches Kinesis.

    Raises:
        ValueError: The device is open already, as the named instrument.
    """
    key = (simulation, serial_number)
    with _open_devices_lock:
        holder = _open_devices.get(key)
        if holder is not None:
            raise ValueError(
                f"{'Simulated d' if simulation else 'D'}evice {serial_number} is "
                f"open already, as {holder!r}; close it first. A second "
                f"connection would break the first: Kinesis would stop updating "
                f"its position."
            )
        _open_devices[key] = name


def _release_device(simulation: bool, serial_number: str) -> None:
    """Forget a device :func:`_claim_device` registered."""
    with _open_devices_lock:
        _open_devices.pop((simulation, serial_number), None)


def _device_prefixes(device: Any) -> list[int]:
    """The ``DevicePrefix…`` constants of a Kinesis device class."""
    return [
        int(field.GetValue(None))
        for field in device.GetType().GetFields()
        if field.IsStatic and str(field.Name).startswith("DevicePrefix")
    ]


def _acquire_simulation() -> None:
    global _simulation_users
    from Thorlabs.MotionControl.DeviceManagerCLI import SimulationManager

    with _simulation_lock:
        if _simulation_users == 0:
            SimulationManager.Instance.InitializeSimulations()
        _simulation_users += 1


def _release_simulation() -> None:
    global _simulation_users
    from Thorlabs.MotionControl.DeviceManagerCLI import SimulationManager

    with _simulation_lock:
        _simulation_users -= 1
        if _simulation_users == 0:
            SimulationManager.Instance.UninitializeSimulations()


class KinesisDotNetDevice(_InstrumentBase):
    """What the classes mirroring the Kinesis .NET interfaces need from qcodes.

    That's from the qcodes instrument or channel they're mixed into: the .NET object
    (``dotnet_handle``), connection settings, and the cooperative hooks
    ``_start_device``, ``_add_parameters`` and ``_shut_down_device``.

    A mirroring class names the .NET interface it stands for in
    ``_dotnet_interface``; connecting checks that the .NET object implements
    all of them.
    """

    _dotnet_interface: ClassVar[str | None] = None
    dotnet_decimals_read_back: ClassVar[bool] = True
    """Kinesis rounds positions, velocities and offsets to the stage's units and
    reads from its copy in memory, so settable ``Decimal`` parameters read back what
    it holds (see ``DotNetParameterMixin``)."""
    _device: Any
    _serial_number: str
    _polling_rate_ms: int
    _startup_settings_mode: str | None
    _kinesis_directory: str | None
    _needs_startup_mode: ClassVar[bool] = False
    """Whether connecting loads a motor configuration, so ``startup_settings_mode``
    is required."""

    @property
    def dotnet_handle(self) -> Any:
        """The device's or channel's Kinesis .NET object, such as a ``KCubeDCServo``.

        Its methods and properties are the Kinesis .NET API, for what the driver
        does not cover. Direct use bypasses the parameters: caches of
        parameters that are not volatile do not see changes made here, and changes to
        settings copies (``Get…Params()``) are lost unless written back
        (``Set…Params()``).
        """
        return self._device

    def _dotnet_bound_object(self) -> Any:
        """The object the .NET parameters of this device or channel are bound to."""
        return self._device

    def _dotnet_write_bound_object(self, dotnet_object: Any) -> None:
        """Nothing to write back: the device applies changes directly."""

    def _device_type_id(self) -> str:
        """Kinesis device type: the first two digits of the serial number."""
        return self._serial_number[:2]

    def _startup_mode(self) -> Any:
        """``startup_settings_mode`` as .NET's ``DeviceSettingsUseOptionType``."""
        import clr
        from Thorlabs.MotionControl.DeviceManagerCLI import DeviceConfiguration

        if self._startup_settings_mode is None:
            raise ValueError(missing_startup_mode_message(type(self).__name__))
        option_type = DeviceConfiguration.DeviceSettingsUseOptionType
        valid = dotnet_enum_mapping(clr.GetClrType(option_type))
        if self._startup_settings_mode not in valid:
            raise ValueError(
                f"unknown startup_settings_mode {self._startup_settings_mode!r}; "
                f"valid: {list(valid)}"
            )
        return getattr(option_type, self._startup_settings_mode)

    def _check_dotnet_interfaces(self) -> None:
        """The .NET object implements every interface this class mirrors."""
        mirrored = {
            interface
            for cls in type(self).__mro__
            if (interface := cls.__dict__.get("_dotnet_interface"))
        }
        implemented = {str(i.Name) for i in self._device.GetType().GetInterfaces()}
        missing = sorted(mirrored - implemented)
        if missing:
            raise TypeError(
                f"{type(self).__name__} mirrors {missing}, which the .NET "
                f"{self._device.GetType().Name} does not implement"
            )

    def _start_device(self) -> None:
        """Bring the device into operation (extended by the interface classes)."""

    def _add_parameters(self) -> None:
        """Add parameters and submodules (extended by the interface classes)."""

    def _shut_down_device(self, device: Any) -> None:
        """Take the device out of operation (extended by the interface classes)."""


class ThorlabsKinesisDotNetInstrument(KinesisDotNetDevice, Instrument):
    """Base class of the Thorlabs Kinesis .NET instruments.

    Connects to the device, checks the model and the mirrored interfaces,
    starts the device, then lets the mirroring classes add their parameters.

    Args:
        name: Instrument name.
        serial_number: Serial number of the device (also of a simulated one).
        simulation: See :class:`KinesisDotNetKWArgs`.
        polling_rate_ms: See :class:`KinesisDotNetKWArgs`.
        startup_settings_mode: See :class:`KinesisDotNetKWArgs`.
        decimal_as_float: See :class:`KinesisDotNetKWArgs`.
        kinesis_directory: See :class:`KinesisDotNetKWArgs`.
        **kwargs: Passed to ``Instrument``.

    Raises:
        ValueError: The device is not one of ``_known_models``, or an unknown
            ``startup_settings_mode``.
        TypeError: The device does not implement an interface the driver mirrors.
    """

    _kinesis_assemblies: ClassVar[tuple[str, ...]] = ()
    """Kinesis assemblies the device needs, besides the DeviceManagerCLI."""
    _known_models: ClassVar[tuple[str, ...]] = ()
    """Models this driver was tested with (``GetDeviceInfo().Name``)."""
    _stepper: ClassVar[bool] = False
    """Whether the device drives stepper motors, whose stage entries set phase
    powers."""
    _kinesis_device_type: ClassVar[str | None] = None
    """Kinesis device type of this driver's devices (the serial's first two digits),
    for :meth:`available_stages` before connecting."""

    model: Parameter[str, Self]
    """Model of the device."""
    serial_number: Parameter[str, Self]
    """Serial number of the device."""
    firmware_version: Parameter[str, Self]
    """Firmware version of the device."""

    @classmethod
    def available_stages(
        cls, kinesis_directory: str | None = None
    ) -> list[KinesisStage]:
        """The stages Kinesis offers for this driver's devices (``actuator_name``).

        From Kinesis' stage database, with each entry's hardware revisions, travel,
        velocity and acceleration limits and, for steppers, phase powers. Kinesis
        loads any of them, whatever the controller's revision, so check that the
        entry fits the controller and the stage. Works without a device.

        Args:
            kinesis_directory: Kinesis' install directory; default: its standard one.

        Returns:
            One entry per stage name, each with the hardware revisions it's meant for.

        Raises:
            NotImplementedError: The driver doesn't name its device type.
        """
        if cls._kinesis_device_type is None:
            raise NotImplementedError(f"{cls.__name__} names no Kinesis device type")
        return kinesis_stages(kinesis_directory, cls._kinesis_device_type, cls._stepper)

    def __init__(
        self,
        name: str,
        serial_number: str,
        simulation: bool = False,
        polling_rate_ms: int = 250,
        startup_settings_mode: StartupMode | None = None,
        decimal_as_float: bool = True,
        kinesis_directory: str | None = None,
        **kwargs: Unpack[InstrumentBaseKWArgs],
    ) -> None:
        """Connect to the device; arguments as in the class docstring."""
        if not isinstance(decimal_as_float, bool):
            raise TypeError(
                f"decimal_as_float must be a bool, got {decimal_as_float!r}"
            )
        self.decimal_as_float = decimal_as_float
        self._device = None
        self._simulation = False
        self._claimed = False  # registered in _open_devices
        self._serial_number = str(serial_number)
        self._polling_rate_ms = polling_rate_ms
        if startup_settings_mode is None and self._needs_startup_mode:
            raise ValueError(missing_startup_mode_message(type(self).__name__))
        self._startup_settings_mode = startup_settings_mode
        self._kinesis_directory = kinesis_directory
        super().__init__(name, **kwargs)

        try:
            self._claimed_simulation = bool(simulation)
            _claim_device(self._claimed_simulation, self._serial_number, self.full_name)
            self._claimed = True
            load_kinesis_assemblies(
                kinesis_directory,
                ("Thorlabs.MotionControl.DeviceManagerCLI", *self._kinesis_assemblies),
            )
            if startup_settings_mode is not None:
                self._startup_mode()  # unknown value: fail before connecting
            self._register_exit_handler()
            if simulation:
                _acquire_simulation()
                self._simulation = True
            from Thorlabs.MotionControl.DeviceManagerCLI import DeviceManagerCLI

            DeviceManagerCLI.BuildDeviceList()
            device = self._create_device(self._serial_number)
            try:
                device.Connect(self._serial_number)
            except KeyboardInterrupt:  # it may have connected meanwhile
                with contextlib.suppress(Exception):
                    device.Disconnect(True)
                raise
            except Exception as error:
                hint = connect_hint(
                    self._serial_number,
                    [str(s) for s in DeviceManagerCLI.GetDeviceList()],
                    _device_prefixes(device),
                    type(self).__name__,
                    self._simulation,
                )
                if hint is None:
                    raise
                raise ValueError(hint) from error
            self._device = device  # connected: close() disconnects it
            self._device_info = self._device.GetDeviceInfo()
            model = str(self._device_info.Name).strip()
            if model not in self._known_models:
                raise ValueError(
                    f"{model!r} is not a known model of {type(self).__name__} "
                    f"(tested: {', '.join(self._known_models)})."
                )
            self._check_dotnet_interfaces()
            self._start_device()
            self._add_parameters()
        except BaseException:  # also Ctrl+C: the device would stay connected
            self.close()
            raise
        self.connect_message()

    def _create_device(self, serial_number: str) -> Any:
        """Create the .NET device object (subclass hook)."""
        raise NotImplementedError

    def _add_parameters(self) -> None:
        super()._add_parameters()
        info = self._device_info
        self.model = self.add_parameter(
            "model",
            get_cmd=lambda: str(info.Name).strip(),
            docstring="Model of the device.",
        )
        self.serial_number = self.add_parameter(
            "serial_number",
            get_cmd=lambda: self._serial_number,
            docstring="Serial number of the device.",
        )
        self.firmware_version = self.add_parameter(
            "firmware_version",
            get_cmd=lambda: str(info.FirmwareVersion),
            docstring="Firmware version of the device.",
        )

    def get_idn(self) -> dict[str, str | None]:
        """Vendor, model, serial number and firmware, from the device information."""
        info = self._device_info
        return {
            "vendor": "Thorlabs",
            "model": str(info.Name).strip(),
            "serial": self._serial_number,
            "firmware": str(info.FirmwareVersion),
        }

    def _shut_down_device(self, device: Any) -> None:
        for submodule in self.submodules.values():
            if isinstance(submodule, ThorlabsKinesisDotNetChannel):
                submodule._shut_down()
        try:
            super()._shut_down_device(device)
        finally:
            device.Disconnect(True)

    def close(self) -> None:
        """Disconnect the device; every step runs even if an earlier one fails.

        A second call does nothing: qcodes' ``close()`` strips the attributes.
        """
        device = getattr(self, "_device", None)
        self._device = None
        try:
            if device is not None:
                try:
                    self._shut_down_device(device)
                except Exception:
                    self.log.exception("Failed to shut down the device")
        finally:  # also on Ctrl+C while the device shuts down
            if getattr(self, "_simulation", False):
                self._simulation = False
                try:
                    _release_simulation()
                except Exception:
                    self.log.exception("Failed to release the Kinesis simulation")
            if getattr(self, "_claimed", False):
                self._claimed = False
                _release_device(self._claimed_simulation, self._serial_number)
            super().close()

    def _register_exit_handler(self) -> None:
        # qcodes closes all instruments at exit, but pythonnet, imported
        # later, shuts .NET down first (exit handlers run last-in first-out).
        # Registered after pythonnet, this handler runs before it.
        reference = weakref.ref(self)

        def close_at_exit() -> None:
            instrument = reference()
            # close() strips all attributes of a closed qcodes instrument
            if (
                instrument is not None
                and getattr(instrument, "_device", None) is not None
            ):
                instrument.close()

        atexit.register(close_at_exit)


class ThorlabsKinesisDotNetChannel(KinesisDotNetDevice, InstrumentChannel):
    """Base class of the channels of multi-channel Kinesis devices, such as the BSC203.

    Each channel is its own .NET object (``GetChannel(n)``) and is started and given
    parameters like a single-channel device. The parent shuts its channels
    down when it closes; a channel that fails while it's built shuts itself down.

    Args:
        parent: The instrument the channel belongs to.
        name: Channel name.
        dotnet_channel: The .NET channel object.
        **kwargs: Passed to ``InstrumentChannel``.
    """

    def __init__(
        self,
        parent: ThorlabsKinesisDotNetInstrument,
        name: str,
        dotnet_channel: Any,
        **kwargs: Unpack[InstrumentBaseKWArgs],
    ) -> None:
        """A submodule of ``parent``; arguments as in the class docstring."""
        super().__init__(parent, name, **kwargs)
        self._device = dotnet_channel
        self._serial_number = str(dotnet_channel.DeviceID).strip()  # e.g. '70000001-1'
        self._polling_rate_ms = parent._polling_rate_ms
        self._startup_settings_mode = parent._startup_settings_mode
        self._kinesis_directory = parent._kinesis_directory
        self._check_dotnet_interfaces()
        try:
            self._start_device()
            self._add_parameters()
        except BaseException:  # also Ctrl+C
            self._shut_down()  # the parent shuts down only the channels it holds
            raise

    def _shut_down(self) -> None:
        """Take the channel out of operation; the parent then disconnects the device."""
        device, self._device = self._device, None
        if device is not None:
            try:
                self._shut_down_device(device)
            except Exception:
                self.log.exception("Failed to shut down the channel")
