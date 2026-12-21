# Migrating from the older Thorlabs drivers

From the drivers that use the Kinesis C API or APT (`Thorlabs_KDC101`, `Thorlabs_TDC001`, `Thorlabs_K10CR1`, `Thorlabs_MFF10x`, `Thorlabs_PRM1Z8`, `Thorlabs_KLS1550`) to the Kinesis .NET drivers ([README.md](README.md)).

| Before | Now |
|---|---|
| `Thorlabs_KDC101(name, serial_number, dll_path, dll_dir, simulation, polling, home)` | `ThorlabsKDC101(name, serial_number, actuator_name, startup_settings_mode=..., simulation, polling_rate_ms, kinesis_directory)`; call `home()` instead of `home=True` |
| `Thorlabs_K10CR1(name, device_id, apt)`, `Thorlabs_MFF10x(...)`, `Thorlabs_PRM1Z8(...)` | `ThorlabsK10CR1(name, serial_number, ...)`, `ThorlabsMFF10x(...)`, `ThorlabsKDC101(..., actuator_name="PRM1-Z8")`; no `apt` object |
| `go_home(block)` | `home(block, timeout)` |
| `move_to`, `move_by`, `jog`, `move_continuous`, `stop(immediate)`, `is_moving()` | the same names; motions return a `Motion` (a `concurrent.futures.Future`) |
| `wait_for_completion(status, max_time)`; moves longer than 15 s raise | `motion.result(timeout)`; no limit on a motion's length |
| `position_async` (K10CR1) | `move_to(position, block=False)` |
| `identify()` | `identify_device()` |
| units always `°` | the stage's units from Kinesis, such as `mm` for a linear stage |
| `min_position`, `max_position` | `advanced_motor_limits.length_minimum`, `.length_maximum`, read-only: their .NET properties have no setter |
| `velocity`, `acceleration` (K10CR1: `velocity_max`, `velocity_min`, `velocity_acceleration`) | `velocity_parameters.max_velocity`, `.min_velocity`, `.acceleration` |
| `jog_velocity`, `jog_acceleration`, `jog_mode`, `jog_step_size`, `stop_mode` | `jog_parameters.max_velocity`, `.acceleration`, `.jog_mode`, `.step_size`, `.stop_mode` |
| `homing_velocity` (K10CR1: `move_home_velocity`, `move_home_direction`, `move_home_limit_switch`, `move_home_zero_offset`) | `home_parameters.velocity`, `.direction`, `.limit_switch`, `.offset_distance` |
| `soft_limits_mode` | `motor_position_limits.limits_software_approach_policy`, read-only; set it through the .NET object: `stage.dotnet_handle.SetLimitsSoftwareApproachPolicy(...)` |
| values such as `'stepped'`, `'immediate'`, `'disallow'` | the .NET enum names, such as `'SingleStep'`, `'Immediate'`, `'DisallowIllegalMoves'`; each parameter's `val_mapping` lists them |
| KLS1550: `power` in W, set sets the setpoint, get reads the measured power | `power_setpoint` in mW, as Kinesis reports it, sets and reads the setpoint; `power` in mW reads the measured power, read-only |
| KLS1550: `enable_output()`, `disable_output()` | `output_enabled(True)`, `output_enabled(False)` |
