import numpy as np
import pytest

from qcodes_contrib_drivers.drivers.Keysight.Keysight_E8267D import Keysight_E8267D


@pytest.fixture(scope="function", name="driver")
def _make_driver():
    """Create a simulated Keysight E8267D signal generator."""
    driver = Keysight_E8267D(
        "Keysight_E8267D",
        address="GPIB::1::INSTR",
        pyvisa_sim_file="qcodes_contrib_drivers.sims:Keysight_E8267D.yaml",
    )
    yield driver
    driver.close()


def test_init(driver: Keysight_E8267D) -> None:
    idn = driver.IDN()
    assert idn["vendor"] == "Agilent Technologies"
    assert idn["model"] == "E8267D"


def test_deprecated_aliases(driver: Keysight_E8267D) -> None:
    assert driver.frequency_offset is driver.freq_offset
    assert driver.frequency_mode is driver.freq_mode
    assert driver.status is driver.output_rf
    assert driver.modulation_rf_enabled is driver.modulation_rf


def test_frequency(driver: Keysight_E8267D) -> None:
    driver.frequency(2.5e9)
    assert driver.frequency() == pytest.approx(2.5e9)


def test_phase_is_sent_in_radians(driver: Keysight_E8267D) -> None:
    driver.phase(90)
    assert float(driver.ask("PHASE?")) == pytest.approx(np.pi / 2)
    assert driver.phase() == pytest.approx(90)


def test_on_off(driver: Keysight_E8267D) -> None:
    driver.on()
    assert driver.output_rf() is True
    driver.off()
    assert driver.output_rf() is False


@pytest.mark.parametrize("degrees", [-180, -45.5, 0, 90, 180])
def test_angle_conversion_round_trip(degrees: float) -> None:
    radians = Keysight_E8267D.deg_to_rad(degrees)
    assert radians == pytest.approx(np.deg2rad(degrees))
    assert Keysight_E8267D.rad_to_deg(str(radians)) == pytest.approx(degrees)
