"""Tests for polling recovery and unavailable miners."""

import unittest
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.miner.coordinator import MinerCoordinator


def _coordinator_with_miner(miner) -> MinerCoordinator:
    """Create a coordinator focused on update behavior."""
    coordinator = MinerCoordinator.__new__(MinerCoordinator)
    coordinator.ip = "192.168.1.10"
    coordinator.username = None
    coordinator.password = None
    coordinator.miner = miner
    coordinator._entry_id = "entry"
    coordinator.hass = Mock()
    coordinator._async_store_profile = AsyncMock()
    return coordinator


class MinerCoordinatorTest(unittest.IsolatedAsyncioTestCase):
    """Verify miners recover and communication failures remain visible."""

    @patch("custom_components.miner.coordinator.MinerFactory")
    async def test_polling_recovers_after_rediscovery(self, factory_cls: Mock) -> None:
        """Rediscovered miners supply data even when revalidation is broken."""
        for validation in (True, False, ValueError("Invalid firmware date")):
            with self.subTest(validation=validation):
                old_miner = AsyncMock()
                old_miner.revalidate.return_value = False
                replacement = AsyncMock()
                if isinstance(validation, Exception):
                    replacement.revalidate.side_effect = validation
                else:
                    replacement.revalidate.return_value = validation
                data = object()
                replacement.get_data.return_value = data
                factory_cls.return_value.get_miner = AsyncMock(return_value=replacement)
                coordinator = _coordinator_with_miner(old_miner)

                self.assertIs(await coordinator._async_update_data(), data)
                coordinator._async_store_profile.assert_awaited_with(data)

    @patch("custom_components.miner.coordinator.MinerFactory")
    async def test_unidentified_miner_is_unavailable(self, factory_cls: Mock) -> None:
        """An unidentified miner fails the update instead of returning stale data."""
        miner = AsyncMock()
        miner.revalidate.return_value = False
        factory_cls.return_value.get_miner = AsyncMock(return_value=None)
        coordinator = _coordinator_with_miner(miner)

        with self.assertRaises(UpdateFailed):
            await coordinator._async_update_data()

    @patch("custom_components.miner.coordinator.MinerFactory")
    async def test_failed_data_retrieval_is_unavailable(
        self, factory_cls: Mock
    ) -> None:
        """Advisory revalidation must not hide communication failures."""
        miner = AsyncMock()
        miner.revalidate.return_value = False
        miner.get_data.side_effect = ConnectionError("Offline")
        factory_cls.return_value.get_miner = AsyncMock(return_value=miner)
        coordinator = _coordinator_with_miner(miner)

        with self.assertRaises(UpdateFailed):
            await coordinator._async_update_data()

        coordinator._async_store_profile.assert_not_awaited()

    async def test_reloads_once_when_miner_comes_online(self) -> None:
        """Controls skipped at setup are added by one reload on the first good poll."""
        miner = AsyncMock()
        miner.revalidate.return_value = True
        miner.get_data.return_value = object()
        coordinator = _coordinator_with_miner(miner)
        coordinator.reload_when_online = True

        await coordinator._async_update_data()
        await coordinator._async_update_data()

        coordinator.hass.config_entries.async_schedule_reload.assert_called_once_with(
            "entry"
        )
        self.assertFalse(coordinator.reload_when_online)

    async def test_no_reload_when_set_up_online(self) -> None:
        """A miner reachable at setup already has its controls."""
        miner = AsyncMock()
        miner.revalidate.return_value = True
        miner.get_data.return_value = object()
        coordinator = _coordinator_with_miner(miner)

        await coordinator._async_update_data()

        coordinator.hass.config_entries.async_schedule_reload.assert_not_called()

    @patch("custom_components.miner.coordinator.MinerFactory")
    async def test_no_reload_while_offline(self, factory_cls: Mock) -> None:
        """A failed poll keeps the reload pending for when the miner answers."""
        factory_cls.return_value.get_miner = AsyncMock(return_value=None)
        coordinator = _coordinator_with_miner(None)
        coordinator.reload_when_online = True

        with self.assertRaises(UpdateFailed):
            await coordinator._async_update_data()

        coordinator.hass.config_entries.async_schedule_reload.assert_not_called()
        self.assertTrue(coordinator.reload_when_online)
