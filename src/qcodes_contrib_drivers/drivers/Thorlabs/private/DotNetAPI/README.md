# Thorlabs Kinesis .NET drivers

QCoDeS drivers for Thorlabs motion controllers and laser sources, through the Thorlabs Kinesis .NET API.

| Device | Driver | Module | Replaces |
|---|---|---|---|
| KDC101 K-Cube DC servo | `ThorlabsKDC101` | `thorlabs_kdc101_dotnet.py` | `Thorlabs_KDC101` |
| PRM1Z8 rotation stage, on a KDC101 | `ThorlabsKDC101(..., actuator_name="PRM1-Z8")` | `thorlabs_kdc101_dotnet.py` | `Thorlabs_PRM1Z8` |
| TDC001 T-Cube DC servo | `ThorlabsTDC001` | `thorlabs_tdc001_dotnet.py` | `Thorlabs_TDC001` |
| TST001 T-Cube stepper, e.g. with a ZST6 | `ThorlabsTST001` | `thorlabs_tst001_dotnet.py` | (new) |
| K10CR1 cage rotator | `ThorlabsK10CR1` | `thorlabs_k10cr1_dotnet.py` | `Thorlabs_K10CR1` |
| BSC203 benchtop stepper controller | `ThorlabsBSCxxx` | `thorlabs_bscxxx_dotnet.py` | (new) |
| MFF10x filter flippers reporting `MFF101` or `MFF002` | `ThorlabsMFF10x` | `thorlabs_mff10x_dotnet.py` | `Thorlabs_MFF10x` |
| KLS635, KLS1550 K-Cube laser sources | `ThorlabsKLSnnn` | `thorlabs_klsnnn_dotnet.py` | `Thorlabs_KLS1550` |

The drivers they replace use the Kinesis C API or APT and stay in this folder. Whether and when they're deprecated is for the maintainers of Qcodes_contrib_drivers to decide ([#262](https://github.com/QCoDeS/Qcodes_contrib_drivers/pull/262)).

A driver accepts only the models in its `_known_models`, as the device reports itself in `GetDeviceInfo().Name`. The KLS driver knows only the simulator's `KLSnnn` so far, and refuses a real KLS635 or KLS1550 until the name it reports is known; other BSC20x and MFF10x models need the same check.

## Requirements

- **Windows,** with Thorlabs Kinesis installed. The drivers load its assemblies from `%ProgramFiles%\Thorlabs\Kinesis`, or from `kinesis_directory`.
- **pythonnet,** and Python of the same bitness as Kinesis: 64-bit Python needs 64-bit Kinesis. The 32-bit Kinesis installs to `%ProgramFiles(x86)%`, where 64-bit Python can't load it.
- **The Kinesis Simulator** for tests without hardware: start it, add the devices, and pass `simulation=True`.

## Usage

```python
from qcodes_contrib_drivers.drivers.Thorlabs.thorlabs_kdc101_dotnet import (
    ThorlabsKDC101,
)

stage = ThorlabsKDC101(
    "stage",
    "27000001",
    actuator_name="PY004Z8 Yaw",
    startup_settings_mode="UseFileSettings",
)
stage.home()
stage.position(5.0)  # moves, waits
motion = stage.move_to(10.0, block=False)  # returns at once
motion.result(timeout=30)
stage.velocity_parameters.max_velocity(2.0)
```

The stage names `actuator_name` takes come from Kinesis' stage database. `available_stages()` lists them for a driver, without a device, with each entry's hardware revisions, travel, velocity and acceleration limits and, for steppers, phase powers. Kinesis loads any entry into a device of the type, whatever its revision, so pick the one that fits:

```python
[s for s in ThorlabsTST001.available_stages() if s.part_number == "ZST6"]
# ZST6(B): revision 1, 60 % / 20 %;  HS ZST6(B): revision 3, 30 % / 5 %
```

`startup_settings_mode` decides whether connecting writes the stage's settings to the device; the motor drivers require it:

- `'UseDeviceSettings'` keeps the device's own parameters and writes nothing.
- `'UseFileSettings'` writes the stage's settings (`actuator_name`, else the stage set in the Kinesis application) to the device's working memory, never its EEPROM.
- `'UseConfiguredSettings'` does what the Kinesis application is set to do for this device (File, Options, Device Options, Settings preference).

## Choices these drivers make

- **Kinesis .NET, through pythonnet.** It brings completion callbacks, typed exceptions, the enums and the stage database from the DLL, the Kinesis application's settings, and the Kinesis Simulator for tests. Kinesis is Windows-only, and so are these drivers. The C API (as in the older drivers here) is Windows-only too and works with the simulator, but drops the callbacks, typed exceptions and enums from the DLL. Thorlabs' serial protocol (as pylablib uses) would run outside Windows, without Kinesis and without the simulator.
- **`startup_settings_mode` is required, without a default,** for the motor drivers (KDC101, TDC001, TST001, K10CR1, BSC20x). A default of `'UseConfiguredSettings'` would follow the Kinesis application's setting for each device. Open for discussion.
- **Connecting writes the stage's settings only when Kinesis takes them from the PC** (`'UseFileSettings'`, or `'UseConfiguredSettings'` with the device set to "Use Stored Settings"). With the device's own parameters, `actuator_name` is refused, since a stage chosen in code takes effect only through that write. Without a known stage nothing is written. Writing at every connect, as before, overwrote settings stored in the device.
- **The MFF and KLS drivers load no configuration when connecting,** so `startup_settings_mode` has no effect on them. Neither device has a stage, so no setting is known that a configuration would bring; Thorlabs' MFF example loads none, though the .NET help's examples call `GetDeviceConfiguration()` and `GetLaserSourceConfiguration()`. Loading it would add the startup mode to these drivers too.
- **Connecting doesn't enable the device,** since connecting shouldn't change the instrument: a motor someone disabled to move it by hand stays disabled until `enable_device()` or `enabled(True)`, and a move on it fails with Kinesis' `DeviceNotEnabledException`. Thorlabs' examples enable at connect. Whether real controllers start up enabled is not yet checked on hardware.
- **Motions block by default and return a handle** (`Motion`, a `concurrent.futures.Future`), completed by Kinesis' callback. Blocking lets sweeps set `position` like any parameter; the handle serves non-blocking use, with threads or asyncio. There's no computed timeout, since one computed from velocities is wrong whenever the profile differs; `timeout` is an optional guard.
- **A blocking motion fails instead of hanging.** Kinesis' exception is raised if it reports one after the callback. While a blocking call waits, `MotionFailed` is raised when the motor is disabled, or stays idle 5 s without its callback, as when the device ignores the command. Any motion resets the 5 s, so no motion is limited in length. The handle of a non-blocking motion is watched by nothing: its `result()` waits for Kinesis' callback, so after a command the device ignored it waits for ever, unless given a timeout. The exception is `move_continuous()`, which has no callback: its handle completes once the motor has stood idle for those 5 s, as after a limit. Closing the device stops a moving motor first (a profiled stop; without it the TST001 went on to its target after the disconnect) and fails all pending handles with `MotionStopped`.
- **When Kinesis doesn't load the stage's limits, the device's velocity and acceleration bound the parameters.** With the device's own parameters, and at times with the stage already stored for the device (depending on the device's earlier state, Kinesis Simulator), Kinesis reports the device's current velocity and acceleration as `advanced_motor_limits`' maxima, in device units (116736 for 0.25 mm/s on a TST001), and the members ending in `_DeviceUnit` read 0. The drivers convert them with the device's `UnitConverter`, so `velocity_maximum` and `acceleration_maximum` read what the device holds, and the move profile's `max_velocity` and `acceleration` can't be set above it; a `KinesisDeviceLimitsWarning` at connect says so. Jogs and homing keep their own velocities, often above the move profile's, so they're bounded only by limits Kinesis loaded from the stage. Without a stage ('Default') there is no maximum. The alternative, the limits from the stage's entry in Kinesis' stage database, would replace what Kinesis reports with a value chosen by a name stored on the PC. Velocities and accelerations of moves, jogs and homing must be above 0, as Kinesis refuses 0 when it's set.
- **A completed motion releases its callback,** which otherwise forms a reference cycle through pythonnet that leaks about 2 kB per motion. A stopped or failed motion keeps it, since Kinesis may still call it.
- **What is set reads back as Kinesis holds it.** Kinesis rounds positions, velocities, accelerations and offsets to the stage's units (acceleration on some DC servos to 0.1), so every settable `Decimal` parameter has `max_val_age=0`, set once in `DotNetParameterMixin`, and its cache reads Kinesis' value rather than the one asked for. A read costs no instrument query: it reads Kinesis' copy. Switching a motor or a laser's output on or off waits until Kinesis reports it, about one polling period, so a read straight afterwards shows the new state. Whether Kinesis' copy matches what the firmware took is not yet checked on hardware.
- **Numbers come back as `float`** (`decimal_as_float=True`); `decimal.Decimal`, which Kinesis uses, is opt-in, since QCoDeS datasets and sweeps don't accept it.
- **The method and attribute names follow other drivers:** `home()`, as pylablib and the Kinesis .NET API name it (the older drivers here say `go_home()`), so scripts work across stages; `dotnet_handle` for the .NET object, as `visa_handle`. Modules and classes follow QCoDeS' naming guide (`thorlabs_kdc101_dotnet.py`, `ThorlabsKDC101`); the modules' `_dotnet` keeps them apart from the older drivers (`KDC101.py`), and is open for discussion. `KLSnnn` and `BSCxxx` are Thorlabs' names for these families.
- **The KLS drivers report power in mW,** as Kinesis does; the older KLS1550 driver uses W. Open for discussion.
- **The KLS's setpoint and measured power are two parameters:** `power_setpoint` sets and reads the setpoint, and `power` reads the measured power. The older KLS1550 driver's `power` set the setpoint and read the measured power, so its cache after a set held a value the next read replaced, and a sweep over it recorded whichever came last. Users of that driver set `power_setpoint` instead.

- **One instrument per device and process.** A second instrument for a device already open, real or simulated, is refused before it reaches Kinesis: Kinesis' own failed `Connect` for the second one stops it updating the first connection's position (Kinesis Simulator). Allowing it would mean a second instrument whose failure silently breaks the first.
- **A stage Kinesis doesn't list for the device type is refused,** before anything is written. Kinesis loads any stage into any motor controller, also a DC servo stage into a TST001 stepper, with its phase powers. Stages added in Kinesis' custom settings file aren't listed and are refused too; allowing them would mean trusting a name the driver can't check.
- **Enum values the .NET enum doesn't define read as `'UNDEFINED_<n>'`** and can't be set, so a snapshot keeps them. Where another Thorlabs source names a value, the driver uses that name: `jog_mode` reads `'Undefined'` for 0, as the C API's `MOT_JogModeUndefined`, which the simulated K10CR1 and BSC203 report. Raising instead would make every snapshot of such a device lose the parameter.

## Migrating

From the older C and APT drivers: see [MIGRATING.md](MIGRATING.md).

## How the drivers are built

- **The classes mirror the Kinesis .NET interfaces.** Each module in `private/DotNetAPI/` is named after its .NET namespace without `Thorlabs.MotionControl.`, such as `GenericMotorCLI_AdvancedMotor.py` for `GenericMotorCLI.AdvancedMotor`, and its classes after the .NET classes they mirror. QCoDeS' driver guide asks for lower-case module names; these private modules keep Kinesis' names so that they can be matched to its help. Open for discussion. A driver combines the mixins for the interfaces its device's .NET class implements. `tests/Thorlabs/test_mirroring.py` checks this against the Kinesis assemblies; its lists name each deviation with the reason: `ADDITIONS` (classes Kinesis doesn't have), `DEVIATIONS` (bound members the mirrored type doesn't have), `RENAMES` (parameters not named after their member) and `READ_FROM` (members read from another .NET type).
- **A device or a channel.** A single-channel device is one instrument that holds the channel's interfaces itself. A device with channels, such as the BSC20x, is an instrument whose channels are `InstrumentChannel`s, each with its own .NET object (`GetChannel(n)`).
- **Parameters bind .NET members by name** (`private/dotnet_integration.py`): `DotNetParameter` reads a .NET property or `Get…()` method on every access and writes it back, converting enums, `Decimal` and integers. A settings object such as `VelocityParameters` is a submodule that reads a fresh copy and writes it back with `Set…Params()`. Connecting checks that every bound member exists.
- **A parameter added after connecting is declared in the class body,** with its value type and docstring, such as `position: DotNetParameter[float, Self]`: its limits or unit come from the device, so `_add_parameters()` creates it, while Sphinx and type checkers read the declaration. `Decimal` members are typed `float`, which they return by default; with `decimal_as_float=False` they return `Decimal`.
- **The Kinesis .NET help** (Kinesis 1.14.60) is the reference for the bound member names. Where a binding doesn't show a fact, such as a unit, a comment cites the help.

## Adding a device

Copy `thorlabs_kdc101_dotnet.py`, the model for a single-channel device, and change what follows. The device's class reference in the Kinesis .NET help shows, in its inheritance diagram, which interfaces to mirror.

- **the base classes:** the mixins that mirror the .NET interfaces the device's class implements in the Kinesis .NET help (for the KDC101's `KCubeDCServo`: `IDCPIDParameters`, `IDeviceScanning`, `GenericKCubeMotorCLI`), then `ThorlabsKinesisDotNetInstrument` last. Connecting checks that the device implements each mixin's `_dotnet_interface`.
- **`_kinesis_assemblies`:** the DLLs the device's namespace needs, besides `DeviceManagerCLI`.
- **`_known_models`:** the models the driver accepts, as the device reports them.
- **`_create_device()`:** the .NET factory, such as `KCubeDCServo.CreateKCubeDCServo(serial)`.
- **`_load_configuration()`:** what connecting loads, such as the stage of a motor. A motor driver needs `startup_settings_mode`.

A device with channels follows `thorlabs_bscxxx_dotnet.py`, where each channel is a `ThorlabsKinesisDotNetChannel`.
