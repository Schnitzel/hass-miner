"""Regression tests for upgrading existing miner configurations."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from custom_components.miner import async_migrate_entry
from custom_components.miner.config_flow import AsicMinerConfigFlow


class MigrationTest(unittest.IsolatedAsyncioTestCase):
    async def test_upgrade_preserves_address_and_settings(self):
        """Both 1.x and early 2.0 entries upgrade without losing settings."""
        for address_key in ("ip", "host"):
            with self.subTest(address_key=address_key):
                settings = {
                    "max_power": 10000,
                    "min_power": 15,
                    "username": "user",
                    "password": "secret",
                }
                entry = SimpleNamespace(
                    version=1, data={address_key: "192.168.1.10", **settings}
                )
                hass = Mock()

                self.assertTrue(await async_migrate_entry(hass, entry))

                hass.config_entries.async_update_entry.assert_called_once_with(
                    entry,
                    data={"host": "192.168.1.10", **settings},
                    version=AsicMinerConfigFlow.VERSION,
                )
