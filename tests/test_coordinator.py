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

    @patch("custom_components.miner.coordinator.async_get_legacy_miner")
    @patch("custom_components.miner.coordinator.MinerFactory")
    async def test_unidentified_miner_is_unavailable(
        self, factory_cls: Mock, get_legacy_miner: AsyncMock
    ) -> None:
        """An unidentified miner fails the update instead of returning stale data."""
        miner = AsyncMock()
        miner.revalidate.return_value = False
        factory_cls.return_value.get_miner = AsyncMock(return_value=None)
        get_legacy_miner.return_value = None
        coordinator = _coordinator_with_miner(miner)

        with self.assertRaises(UpdateFailed):
            await coordinator._async_update_data()

        get_legacy_miner.assert_awaited_with("192.168.1.10")

    @patch("custom_components.miner.coordinator.async_get_legacy_miner")
    @patch("custom_components.miner.coordinator.MinerFactory")
    async def test_braiins_without_graphql_is_read_over_rpc(
        self, factory_cls: Mock, get_legacy_miner: AsyncMock
    ) -> None:
        """When asic-rs cannot read a miner, the Braiins RPC reader takes over."""
        factory_cls.return_value.get_miner = AsyncMock(return_value=None)
        legacy = AsyncMock()
        legacy.revalidate.return_value = True
        data = object()
        legacy.get_data.return_value = data
        get_legacy_miner.return_value = legacy
        coordinator = _coordinator_with_miner(None)

        self.assertIs(await coordinator._async_update_data(), data)
        self.assertIs(coordinator.miner, legacy)
        coordinator._async_store_profile.assert_awaited_with(data)

    @patch("custom_components.miner.coordinator.async_get_legacy_miner")
    @patch("custom_components.miner.coordinator.MinerFactory")
    async def test_asic_rs_takes_over_after_firmware_upgrade(
        self, factory_cls: Mock, get_legacy_miner: AsyncMock
    ) -> None:
        """A miner upgraded to a GraphQL release moves back to asic-rs."""
        legacy = AsyncMock()
        legacy.revalidate.return_value = False
        upgraded = AsyncMock()
        upgraded.revalidate.return_value = True
        data = object()
        upgraded.get_data.return_value = data
        factory_cls.return_value.get_miner = AsyncMock(return_value=upgraded)
        coordinator = _coordinator_with_miner(legacy)

        self.assertIs(await coordinator._async_update_data(), data)
        self.assertIs(coordinator.miner, upgraded)
        get_legacy_miner.assert_not_awaited()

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
