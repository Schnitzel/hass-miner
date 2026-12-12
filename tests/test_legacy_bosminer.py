"""Tests for Braiins OS+ releases without a GraphQL API."""

import asyncio
import json
import socket
import unittest
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

from pyasic_rs.data import HashRateUnit

from custom_components.miner.binary_sensor import BINARY_SENSORS
from custom_components.miner.legacy_bosminer import (
    DATA_COMMANDS,
    LegacyBosMiner,
    LegacyRPCError,
    async_get_legacy_miner,
    bosminer_version,
    model_from_devdetails,
    parse_miner_data,
)
from custom_components.miner.sensor import MINER_SENSORS, _board_sensors, _fan_sensor

MODULE = "custom_components.miner.legacy_bosminer"
FIXTURES = Path(__file__).parent / "fixtures" / "braiins_os_plus_21_04_s9"
RELEASE = "2021-04-29-0-52331c5f-21.04-plus"
BOSMINER = "bosminer-plus-am1-s9 0.7.0-52331c5f"
JOINED = "+".join(DATA_COMMANDS)
INVALID = {"STATUS": [{"STATUS": "E", "Code": 14, "Msg": "Invalid command"}]}
BOSER_VERSION = {
    "STATUS": [{"STATUS": "S", "Msg": "BOSer versions"}],
    "VERSION": [{"API": "3.7", "BOSer": "boser-buildroot 0.1.0-05bd4b38"}],
}
AVALON_VERSION = {
    "STATUS": [{"STATUS": "S", "Msg": "CGMiner versions"}],
    "VERSION": [{"CGMiner": "4.11.1", "API": "3.7", "PROD": "Avalonnano"}],
}


def _fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text())


def _sections() -> dict[str, dict[str, Any]]:
    data = _fixture("data.json")
    return {command: data[command][0] for command in DATA_COMMANDS}


def _s9(ip: str = "192.0.2.10") -> LegacyBosMiner:
    return LegacyBosMiner(ip, model="S9", chain_ids=(6, 7, 8), firmware_version=RELEASE)


def _th(rate) -> float:
    return rate.into_unit(HashRateUnit.TH).value


class FakeBosminer:
    """Serve bosminer RPC replies and its web interface on localhost.

    Like Braiins OS+ 21.04, the web interface answers 404 for GraphQL unless
    ``graphql`` is set, and serves ``page`` as the LuCI login page.
    """

    def __init__(
        self, replies: dict[str, Any], page: str | None = None, graphql: bool = False
    ) -> None:
        self.replies = replies
        self.page = page
        self.graphql = graphql
        self.commands: list[str] = []
        self.requests: list[str] = []

    async def __aenter__(self) -> "FakeBosminer":
        """Start both servers and point the reader at them."""
        self._rpc = await asyncio.start_server(self._serve_rpc, "127.0.0.1", 0)
        self._web = await asyncio.start_server(self._serve_web, "127.0.0.1", 0)
        self._patches = [
            patch(f"{MODULE}.RPC_PORT", self._rpc.sockets[0].getsockname()[1]),
            patch(f"{MODULE}.WEB_PORT", self._web.sockets[0].getsockname()[1]),
        ]
        for active in self._patches:
            active.start()
        return self

    async def __aexit__(self, *exc_info) -> None:
        """Stop the servers and restore the real ports."""
        for active in self._patches:
            active.stop()
        for server in (self._rpc, self._web):
            server.close()
            await server.wait_closed()

    async def _serve_rpc(self, reader, writer) -> None:
        command = json.loads(await reader.read(4096))["command"]
        self.commands.append(command)
        reply = self.replies.get(command, INVALID)
        writer.write(json.dumps(reply).encode() + b"\x00")
        await writer.drain()
        writer.close()

    async def _serve_web(self, reader, writer) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode()
        request = " ".join(head.split(" ", 2)[:2])
        length = 0
        for line in head.split("\r\n")[1:]:
            name, _, value = line.partition(":")
            if name.strip().lower() == "content-length":
                length = int(value)
        await reader.readexactly(length)
        self.requests.append(request)

        status, body = "404 Not Found", ""
        if request == "POST /graphql" and self.graphql:
            status, body = "200 OK", '{"data":{"bosminer":{"info":{"modelName":"S9"}}}}'
        elif request == "GET /cgi-bin/luci" and self.page is not None:
            status, body = "403 Forbidden", self.page
        payload = body.encode()
        writer.write(
            f"HTTP/1.1 {status}\r\nContent-Length: {len(payload)}\r\n"
            "Connection: close\r\n\r\n".encode()
            + payload
        )
        await writer.drain()
        writer.close()


def _s9_replies() -> dict[str, Any]:
    return {
        "version": _fixture("version.json"),
        "devdetails": _fixture("devdetails.json"),
        JOINED: _fixture("data.json"),
    }


class IdentificationTest(unittest.IsolatedAsyncioTestCase):
    """Only Braiins OS+ releases without GraphQL are read over RPC."""

    async def test_identifies_s9_on_braiins_os_plus_21_04(self) -> None:
        """An S9 on 21.04 is identified, with its release from the login page."""
        page = (FIXTURES / "luci_login.html").read_text()
        async with FakeBosminer(_s9_replies(), page) as fake:
            miner = await async_get_legacy_miner("127.0.0.1")

        self.assertIsNotNone(miner)
        self.assertEqual((miner.make, miner.model), ("Antminer", "S9"))
        self.assertEqual(miner.chain_ids, (6, 7, 8))
        self.assertEqual(miner.firmware_version, RELEASE)
        self.assertEqual(fake.requests, ["POST /graphql", "GET /cgi-bin/luci"])

    async def test_release_falls_back_to_bosminer_version(self) -> None:
        """Without a readable login page, the bosminer version is shown."""
        async with FakeBosminer(_s9_replies(), page=None):
            miner = await async_get_legacy_miner("127.0.0.1")

        self.assertEqual(miner.firmware_version, BOSMINER)

    async def test_bosminer_with_graphql_is_left_to_asic_rs(self) -> None:
        """Releases from 21.09 also answer as bosminer, but asic-rs reads them."""
        async with FakeBosminer(_s9_replies(), graphql=True) as fake:
            self.assertIsNone(await async_get_legacy_miner("127.0.0.1"))

        self.assertEqual(fake.commands, ["version"])

    async def test_other_firmware_is_left_to_asic_rs(self) -> None:
        """BOSer releases and other cgminer firmware are not claimed."""
        for version in (BOSER_VERSION, AVALON_VERSION):
            with self.subTest(version=version["VERSION"][0]):
                async with FakeBosminer({"version": version}) as fake:
                    self.assertIsNone(await async_get_legacy_miner("127.0.0.1"))
                self.assertEqual(fake.commands, ["version"])
                self.assertEqual(fake.requests, [])

    async def test_closed_port_is_not_a_miner(self) -> None:
        """Hosts that refuse the RPC port are skipped."""
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            closed_port = sock.getsockname()[1]
        with patch(f"{MODULE}.RPC_PORT", closed_port):
            self.assertIsNone(await async_get_legacy_miner("127.0.0.1"))

    async def test_unexpected_chain_ids_are_used_as_reported(self) -> None:
        """Positions 0 to 2 are fixed only for chains numbered 6 to 8."""
        replies = _s9_replies()
        for row in replies["devdetails"]["DEVDETAILS"]:
            row["ID"] -= 6
        async with FakeBosminer(replies):
            miner = await async_get_legacy_miner("127.0.0.1")

        self.assertEqual(miner.chain_ids, (0, 1, 2))

    async def test_revalidate_detects_firmware_upgrade(self) -> None:
        """Revalidation fails once the miner has GraphQL or runs BOSer."""
        replies = _s9_replies()
        async with FakeBosminer(replies) as fake:
            miner = await async_get_legacy_miner("127.0.0.1")
            self.assertTrue(await miner.revalidate())

            fake.graphql = True
            self.assertFalse(await miner.revalidate())

            fake.graphql = False
            replies["version"] = BOSER_VERSION
            self.assertFalse(await miner.revalidate())

    def test_version_and_model_parsing(self) -> None:
        """The bosminer version and model come from standard RPC replies."""
        self.assertEqual(bosminer_version(_fixture("version.json")), BOSMINER)
        self.assertIsNone(bosminer_version(BOSER_VERSION))
        self.assertEqual(model_from_devdetails(_fixture("devdetails.json")), "S9")
        self.assertEqual(
            model_from_devdetails(
                {"DEVDETAILS": [{"Model": "Bitmain Antminer S19 Pro"}]}
            ),
            "S19 Pro",
        )
        self.assertIsNone(model_from_devdetails({"DEVDETAILS": [{"Model": ""}]}))


class TelemetryTest(unittest.IsolatedAsyncioTestCase):
    """Data read from bosminer RPC replies."""

    async def test_reads_everything_in_one_request(self) -> None:
        """A poll is one joined RPC request."""
        async with FakeBosminer(_s9_replies()) as fake:
            data = await _s9("127.0.0.1").get_data()

        self.assertEqual(fake.commands, [JOINED])
        self.assertEqual(data.device_info.model, "S9")
        self.assertEqual(len(data.hashboards), 3)

    async def test_falls_back_to_one_request_per_command(self) -> None:
        """Releases that refuse joined commands are read command by command."""
        replies = {JOINED: INVALID, **_sections()}
        async with FakeBosminer(replies) as fake:
            data = await _s9("127.0.0.1").get_data()

        self.assertEqual(fake.commands, [JOINED, *DATA_COMMANDS])
        self.assertEqual(len(data.hashboards), 3)

    async def test_missing_summary_fails_the_poll(self) -> None:
        """Without a summary there is nothing to show, so the poll fails."""
        async with FakeBosminer({}):
            with self.assertRaises(LegacyRPCError):
                await _s9("127.0.0.1").get_data()

    def test_parse_matches_fixture(self) -> None:
        """Values come from the bosminer RPC fields."""
        sections = _sections()
        data = parse_miner_data(_s9(), sections)
        summary = sections["summary"]["SUMMARY"][0]
        devs = sections["devs"]["DEVS"]
        tuner = sections["tunerstatus"]["TUNERSTATUS"][0]

        self.assertAlmostEqual(_th(data.hashrate), summary["MHS 1m"] / 1e6)
        self.assertAlmostEqual(
            _th(data.expected_hashrate), sum(d["Nominal MHS"] for d in devs) / 1e6
        )
        self.assertEqual(data.wattage, tuner["ApproximateMinerPowerConsumption"])
        self.assertAlmostEqual(
            data.efficiency, data.wattage / (summary["MHS 1m"] / 1e6)
        )
        self.assertEqual(data.uptime, timedelta(seconds=summary["Elapsed"]))
        self.assertEqual(data.total_chips, 189)
        self.assertTrue(data.is_mining)
        self.assertIsNone(data.mac)
        self.assertIsNone(data.light_flashing)
        self.assertEqual(data.firmware_version, RELEASE)

        # Chains 6 to 8 are boards 0 to 2, as asic-rs numbers them.
        self.assertEqual([b.position for b in data.hashboards], [0, 1, 2])
        temps = sections["temps"]["TEMPS"]
        for board, dev, temp in zip(data.hashboards, devs, temps, strict=True):
            self.assertAlmostEqual(_th(board.hashrate), dev["MHS 1m"] / 1e6)
            self.assertEqual(board.board_temperature, temp["Board"])
            self.assertEqual(board.outlet_chip_temperature, temp["Chip"])
            self.assertEqual(board.working_chips, 63)
        self.assertAlmostEqual(
            data.average_temperature, sum(t["Board"] for t in temps) / 3
        )
        self.assertAlmostEqual(data.hashboards[0].frequency, 483.218856)

        # bosminer lists four fan slots; the S9 has two fans.
        self.assertEqual([f.position for f in data.fans], [0, 1])
        self.assertEqual(data.psu_fans, [])

        pools = data.pools[0].pools
        self.assertEqual(pools[0].url, "stratum+tcp://pool.example.com:3333")
        self.assertTrue(pools[0].active)
        self.assertFalse(pools[1].active)

    def test_missing_board_keeps_positions(self) -> None:
        """A chain that stops reporting leaves a gap instead of renumbering."""
        sections = _sections()
        for command, key in (
            ("devs", "DEVS"),
            ("devdetails", "DEVDETAILS"),
            ("temps", "TEMPS"),
        ):
            sections[command][key] = [
                row for row in sections[command][key] if row["ID"] != 7
            ]

        boards = parse_miner_data(_s9(), sections).hashboards

        self.assertEqual([b.position for b in boards], [0, 1, 2])
        self.assertIsNone(boards[1].hashrate)
        self.assertIsNone(boards[1].board_temperature)
        self.assertIsNotNone(boards[2].hashrate)

    def test_idle_or_negative_hashrate_is_not_mining(self) -> None:
        """A zero or negative hashrate means not mining and no efficiency."""
        for rate in (0.0, -1.0):
            with self.subTest(rate=rate):
                sections = _sections()
                summary = sections["summary"]["SUMMARY"][0]
                for key in ("MHS 1m", "MHS 5s", "MHS av"):
                    summary[key] = rate

                data = parse_miner_data(_s9(), sections)

                self.assertFalse(data.is_mining)
                self.assertIsNone(data.efficiency)

    def test_every_entity_reads_legacy_data(self) -> None:
        """All sensors and binary sensors can read the legacy data."""
        data = parse_miner_data(_s9(), _sections())
        descriptions = list(MINER_SENSORS) + list(BINARY_SENSORS)
        for board in data.hashboards:
            descriptions += _board_sensors(board.position)
        for fan in data.fans:
            descriptions.append(_fan_sensor(fan.position))

        unavailable = set()
        for description in descriptions:
            with self.subTest(key=description.key):
                if description.available_fn(data):
                    description.value_fn(data)
                else:
                    unavailable.add(description.key)

        # The two values bosminer's RPC API does not report.
        self.assertEqual(unavailable, {"fluid_temperature", "light_flashing"})
