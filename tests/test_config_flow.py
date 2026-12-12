"""Tests for identifying a miner while adding it."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from custom_components.miner.config_flow import _connect_and_title


@patch("custom_components.miner.config_flow.async_get_legacy_miner")
@patch("custom_components.miner.config_flow.MinerFactory")
class ConnectTest(unittest.IsolatedAsyncioTestCase):
    """Manual and confirmed entries accept every miner discovery offers."""

    async def test_asic_rs_miner(
        self, factory_cls: Mock, get_legacy_miner: AsyncMock
    ) -> None:
        """Miners asic-rs reads never reach the Braiins RPC reader."""
        miner = Mock(make="Bitaxe", model="Gamma")
        factory_cls.return_value.get_miner = AsyncMock(return_value=miner)

        self.assertEqual(
            await _connect_and_title("192.168.20.10", "root", "secret"),
            (miner, "Bitaxe Gamma (192.168.20.10)"),
        )
        miner.set_auth.assert_called_once_with("root", "secret")
        get_legacy_miner.assert_not_awaited()

    async def test_braiins_without_graphql(
        self, factory_cls: Mock, get_legacy_miner: AsyncMock
    ) -> None:
        """An S9 on an early Braiins OS+ release can be added."""
        factory_cls.return_value.get_miner = AsyncMock(return_value=None)
        legacy = SimpleNamespace(make="Antminer", model="S9")
        get_legacy_miner.return_value = legacy

        self.assertEqual(
            await _connect_and_title("192.168.20.11"),
            (legacy, "Antminer S9 (192.168.20.11)"),
        )

    async def test_unknown_host(
        self, factory_cls: Mock, get_legacy_miner: AsyncMock
    ) -> None:
        """A host neither reader recognizes cannot be added."""
        factory_cls.return_value.get_miner = AsyncMock(return_value=None)
        get_legacy_miner.return_value = None

        with self.assertRaises(ConnectionError):
            await _connect_and_title("192.168.20.12")
