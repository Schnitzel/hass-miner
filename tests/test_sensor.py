"""Verify board sensors against the installed pyasic-rs telemetry model."""

import unittest
from types import SimpleNamespace

from pyasic_rs.data import BoardData

from custom_components.miner.sensor import _board_sensors


def _board(inlet: float | None, outlet: float | None) -> BoardData:
    return BoardData.model_validate(
        {
            "position": 2,
            "hashrate": None,
            "expected_hashrate": None,
            "board_temperature": None,
            "inlet_chip_temperature": inlet,
            "outlet_chip_temperature": outlet,
            "expected_chips": None,
            "working_chips": None,
            "serial_number": None,
            "chips": [],
            "voltage": None,
            "frequency": None,
            "tuned": None,
            "active": None,
        }
    )


class BoardSensorTest(unittest.TestCase):
    """Keep existing entity keys while reading the current temperature fields."""

    def test_temperature_readings(self) -> None:
        """Current bindings supply temperatures, including a valid zero."""
        data = SimpleNamespace(hashboards=[_board(0.0, 65.0)])
        sensors = {sensor.key: sensor for sensor in _board_sensors(2)}

        for key, expected in (
            ("board_2_intake_temperature", 0.0),
            ("board_2_outlet_temperature", 65.0),
        ):
            with self.subTest(key=key):
                self.assertTrue(sensors[key].available_fn(data))
                self.assertEqual(sensors[key].value_fn(data), expected)

    def test_missing_readings_and_boards(self) -> None:
        """Missing telemetry makes sensors unavailable without raising."""
        for boards in ([_board(None, None)], []):
            data = SimpleNamespace(hashboards=boards)
            for sensor in _board_sensors(2):
                with self.subTest(boards=boards, key=sensor.key):
                    self.assertFalse(sensor.available_fn(data))
                    self.assertIsNone(sensor.value_fn(data))
