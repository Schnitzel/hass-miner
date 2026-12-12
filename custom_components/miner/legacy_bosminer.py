"""Read Braiins OS+ releases that have no GraphQL API.

asic-rs identifies Braiins OS+ miners through GraphQL, which the firmware
gained in 21.09, so it finds no miner on older releases such as the 21.04 that
many Antminer S9s still run. Their cgminer-compatible RPC API on port 4028
needs no login and reports everything the sensors show, but it has no control
commands, so these miners get sensors only. Once a miner is upgraded to a
release with GraphQL, revalidation fails and the coordinator hands it back to
asic-rs.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import aiohttp
from pyasic_rs.data import HashRate, HashRateUnit

_LOGGER = logging.getLogger(__name__)

RPC_PORT = 4028
WEB_PORT = 80
CONNECT_TIMEOUT = 5.0  # seconds
REPLY_TIMEOUT = 10.0  # seconds
MAX_REPLY_BYTES = 1_048_576

MAKE = "Antminer"
DATA_COMMANDS = (
    "summary",
    "devs",
    "devdetails",
    "temps",
    "fans",
    "pools",
    "tunerstatus",
)

# bosminer numbers the S9's hash chains 6 to 8, after their connectors, and
# lists four fan slots for its two fans. Boards keep positions 0 to 2, as in
# asic-rs, so a chain that stops reporting leaves a gap instead of renumbering.
_S9_FAMILY = frozenset({"S9", "S9I", "S9J"})
_S9_CHAIN_IDS = (6, 7, 8)
_S9_FAN_COUNT = 2

_MODEL_PREFIX = re.compile(r"^(?:bitmain\s+)?antminer\s+", re.IGNORECASE)
# The LuCI page footer, such as "Braiins OS+ (2021-04-29-0-52331c5f-21.04-plus)".
_RELEASE = re.compile(r"\((\d{4}-\d{2}-\d{2}-\d+-[0-9a-f]+-\d+\.\d+[^()\s]*)\)")
# The query asic-rs sends to identify a Braiins miner.
_GRAPHQL_QUERY = {"query": "{ bosminer { info { modelName } } }"}


class LegacyRPCError(Exception):
    """The miner refused a command or sent something that is not an RPC reply."""


@dataclass(frozen=True, kw_only=True, slots=True)
class LegacyDeviceInfo:
    make: str
    model: str


@dataclass(frozen=True, kw_only=True, slots=True)
class LegacyBoardData:
    position: int
    hashrate: HashRate | None = None
    board_temperature: float | None = None
    inlet_chip_temperature: float | None = None
    outlet_chip_temperature: float | None = None
    working_chips: int | None = None
    voltage: float | None = None
    frequency: float | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class LegacyFanData:
    position: int
    rpm: float | None


@dataclass(frozen=True, kw_only=True, slots=True)
class LegacyPoolData:
    url: str | None
    active: bool | None
    accepted_shares: int | None
    rejected_shares: int | None


@dataclass(frozen=True, kw_only=True, slots=True)
class LegacyPoolGroupData:
    pools: list[LegacyPoolData]


@dataclass(frozen=True, kw_only=True, slots=True)
class LegacyMinerData:
    """The fields of pyasic-rs ``MinerData`` that the integration reads."""

    mac: str | None
    device_info: LegacyDeviceInfo
    firmware_version: str
    hashboards: list[LegacyBoardData]
    hashrate: HashRate | None
    expected_hashrate: HashRate | None
    total_chips: int | None
    fans: list[LegacyFanData]
    psu_fans: list[LegacyFanData]
    average_temperature: float | None
    fluid_temperature: float | None
    wattage: float | None
    efficiency: float | None
    light_flashing: bool | None
    uptime: timedelta | None
    is_mining: bool
    pools: list[LegacyPoolGroupData]


class LegacyBosMiner:
    """A miner on a Braiins OS+ release without GraphQL, read over RPC."""

    make = MAKE
    # These releases have no control commands over RPC.
    supports_restart = False
    supports_set_power_limit = False
    supports_set_fault_light = False
    supports_pause = False
    supports_resume = False

    def __init__(
        self,
        ip: str,
        *,
        model: str,
        chain_ids: Sequence[int],
        firmware_version: str,
    ) -> None:
        self.ip = ip
        self.model = model
        self.chain_ids = tuple(chain_ids)
        self.firmware_version = firmware_version

    def set_auth(self, username: str, password: str) -> None:
        """Do nothing: the RPC API has no login."""

    async def revalidate(self) -> bool:
        """Return whether the miner still runs a release without GraphQL."""
        try:
            reply = await async_rpc(self.ip, "version")
        except (OSError, TimeoutError, LegacyRPCError):
            return False
        return bosminer_version(reply) is not None and await _async_lacks_graphql(
            self.ip
        )

    async def get_data(self) -> LegacyMinerData:
        """Read the miner's status, normally in one RPC request."""
        sections = await _async_read_sections(self.ip)
        if sections["summary"] is None:
            raise LegacyRPCError(f"{self.ip} did not return a summary")
        return parse_miner_data(self, sections)


async def async_get_legacy_miner(
    ip: str, connect_timeout: float = CONNECT_TIMEOUT
) -> LegacyBosMiner | None:
    """Return a reader for ``ip`` if it runs Braiins OS+ without GraphQL."""
    try:
        reply = await async_rpc(ip, "version", connect_timeout=connect_timeout)
        version = bosminer_version(reply)
        if version is None or not await _async_lacks_graphql(ip):
            return None
        details = await async_rpc(ip, "devdetails")
    except (OSError, TimeoutError, LegacyRPCError):
        return None

    model = model_from_devdetails(details)
    if model is None:
        return None
    chain_ids = sorted(
        {
            row["ID"]
            for row in _rows(details, "DEVDETAILS")
            if isinstance(row.get("ID"), int)
        }
    )
    if model.upper() in _S9_FAMILY and set(chain_ids) <= set(_S9_CHAIN_IDS):
        chain_ids = list(_S9_CHAIN_IDS)
    release = await _async_read_release(ip)
    _LOGGER.debug(
        f"Reading {MAKE} {model} at {ip} over RPC: bosminer {version} "
        "has no GraphQL API"
    )
    return LegacyBosMiner(
        ip, model=model, chain_ids=chain_ids, firmware_version=release or version
    )


def bosminer_version(reply: dict[str, Any]) -> str | None:
    """Return the bosminer version from a ``version`` reply.

    Releases built on BOSer answer as ``BOSer`` instead and always have GraphQL.
    """
    for row in _rows(reply, "VERSION"):
        if "BOSer" not in row and row.get("BOSminer"):
            return str(row["BOSminer"])
    return None


def model_from_devdetails(reply: dict[str, Any]) -> str | None:
    """Return the model, such as ``S9``, from a ``devdetails`` reply."""
    for row in _rows(reply, "DEVDETAILS"):
        if model := str(row.get("Model") or "").strip():
            return _MODEL_PREFIX.sub("", model) or None
    return None


async def _async_lacks_graphql(ip: str) -> bool:
    """Return whether the web interface answers 404 for GraphQL.

    Any other answer, or none, leaves the miner to asic-rs.
    """
    try:
        status, _ = await _async_http(ip, "POST", "/graphql", json=_GRAPHQL_QUERY)
    except (aiohttp.ClientError, TimeoutError):
        return False
    return status == 404


async def _async_read_release(ip: str) -> str | None:
    """Read the release, such as 21.04, from the LuCI login page footer."""
    try:
        _, page = await _async_http(ip, "GET", "/cgi-bin/luci")
    except (aiohttp.ClientError, TimeoutError):
        return None
    match = _RELEASE.search(page)
    return match.group(1) if match else None


async def _async_http(
    ip: str, method: str, path: str, **kwargs: Any
) -> tuple[int, str]:
    timeout = aiohttp.ClientTimeout(total=REPLY_TIMEOUT, connect=CONNECT_TIMEOUT)
    async with (
        aiohttp.ClientSession(timeout=timeout) as session,
        session.request(
            method, f"http://{ip}:{WEB_PORT}{path}", allow_redirects=False, **kwargs
        ) as response,
    ):
        return response.status, await response.text(errors="replace")


async def async_rpc(
    ip: str,
    command: str,
    *,
    connect_timeout: float = CONNECT_TIMEOUT,
    timeout: float = REPLY_TIMEOUT,
) -> dict[str, Any]:
    """Send a cgminer API command and return the decoded reply.

    Commands joined with ``+`` are answered together, each under its own name.
    """
    async with asyncio.timeout(connect_timeout):
        reader, writer = await asyncio.open_connection(ip, RPC_PORT)
    try:
        async with asyncio.timeout(timeout):
            writer.write(json.dumps({"command": command}).encode())
            await writer.drain()
            raw = await _read_to_eof(reader)
    finally:
        writer.close()

    try:
        reply = json.loads(raw.decode(errors="replace").rstrip("\x00").strip())
    except ValueError as err:
        raise LegacyRPCError(f"{ip} sent a reply that is not JSON") from err
    if not isinstance(reply, dict):
        raise LegacyRPCError(f"{ip} sent an unexpected reply")
    if "STATUS" in reply and not _succeeded(reply):
        raise LegacyRPCError(f"{ip} refused {command}: {_message(reply)}")
    return reply


async def _read_to_eof(reader: asyncio.StreamReader) -> bytes:
    chunks: list[bytes] = []
    size = 0
    while chunk := await reader.read(65_536):
        size += len(chunk)
        if size > MAX_REPLY_BYTES:
            raise LegacyRPCError("reply is too large")
        chunks.append(chunk)
    return b"".join(chunks)


async def _async_read_sections(ip: str) -> dict[str, dict[str, Any] | None]:
    """Return each data command's reply, or None for a command that failed."""
    try:
        reply = await async_rpc(ip, "+".join(DATA_COMMANDS))
    except LegacyRPCError:
        reply = {}
    sections = {command: _section(reply, command) for command in DATA_COMMANDS}
    if sections["summary"] is None:
        # Joined commands are a cgminer extension; ask for each one instead.
        for command in DATA_COMMANDS:
            try:
                sections[command] = await async_rpc(ip, command)
            except LegacyRPCError:
                sections[command] = None
    return sections


def _section(reply: dict[str, Any], command: str) -> dict[str, Any] | None:
    """Return one command's reply out of a ``+``-joined request."""
    value = reply.get(command)
    if isinstance(value, list) and value and isinstance(value[0], dict):
        if _succeeded(value[0]):
            return value[0]
    return None


def _succeeded(reply: dict[str, Any]) -> bool:
    status = reply.get("STATUS")
    if isinstance(status, list) and status and isinstance(status[0], dict):
        return status[0].get("STATUS") in ("S", "I")
    return False


def _message(reply: dict[str, Any]) -> str:
    status = reply.get("STATUS")
    if isinstance(status, list) and status and isinstance(status[0], dict):
        return str(status[0].get("Msg") or status[0].get("STATUS"))
    return "unknown error"


def parse_miner_data(
    miner: LegacyBosMiner, sections: dict[str, dict[str, Any] | None]
) -> LegacyMinerData:
    """Build the miner's data from bosminer RPC replies."""
    summary = _first(sections.get("summary"), "SUMMARY")
    tuner = _first(sections.get("tunerstatus"), "TUNERSTATUS")
    devs = _by_chain(sections.get("devs"), "DEVS")
    details = _by_chain(sections.get("devdetails"), "DEVDETAILS")
    temps = _by_chain(sections.get("temps"), "TEMPS")

    chain_ids = list(miner.chain_ids)
    chain_ids += sorted(set(devs) - set(chain_ids))
    boards = [
        _board(position, devs.get(chain), details.get(chain), temps.get(chain))
        for position, chain in enumerate(chain_ids)
    ]

    hashrate_mhs = _mhs(summary)
    mining = hashrate_mhs is not None and hashrate_mhs > 0
    wattage = _number(tuner.get("ApproximateMinerPowerConsumption"))
    nominal = [
        value
        for row in devs.values()
        if (value := _number(row.get("Nominal MHS"))) is not None
    ]
    elapsed = _number(summary.get("Elapsed"))
    chips = [b.working_chips for b in boards if b.working_chips is not None]
    board_temps = [
        b.board_temperature for b in boards if b.board_temperature is not None
    ]

    fan_rows = sorted(
        _rows(sections.get("fans"), "FANS"), key=lambda row: _int(row.get("ID")) or 0
    )
    if miner.model.upper() in _S9_FAMILY:
        fan_rows = fan_rows[:_S9_FAN_COUNT]

    pools = [
        LegacyPoolData(
            url=row.get("URL") or None,
            active=_bool(row.get("Stratum Active")),
            accepted_shares=_int(row.get("Accepted")),
            rejected_shares=_int(row.get("Rejected")),
        )
        for row in _rows(sections.get("pools"), "POOLS")
    ]

    return LegacyMinerData(
        mac=None,  # Only the LuCI web interface shows it, after a login.
        device_info=LegacyDeviceInfo(make=miner.make, model=miner.model),
        firmware_version=miner.firmware_version,
        hashboards=boards,
        hashrate=_hashrate(hashrate_mhs),
        expected_hashrate=_hashrate(sum(nominal)) if nominal else None,
        total_chips=sum(chips) if chips else None,
        fans=[
            LegacyFanData(position=position, rpm=_number(row.get("RPM")))
            for position, row in enumerate(fan_rows)
        ],
        psu_fans=[],
        average_temperature=(
            sum(board_temps) / len(board_temps) if board_temps else None
        ),
        fluid_temperature=None,
        wattage=wattage,
        efficiency=(
            wattage / (hashrate_mhs / 1_000_000)
            if mining and wattage is not None
            else None
        ),
        light_flashing=None,
        uptime=timedelta(seconds=elapsed) if elapsed is not None else None,
        is_mining=mining,
        pools=[LegacyPoolGroupData(pools=pools)] if pools else [],
    )


def _board(
    position: int,
    dev: dict[str, Any] | None,
    detail: dict[str, Any] | None,
    temp: dict[str, Any] | None,
) -> LegacyBoardData:
    dev, detail, temp = dev or {}, detail or {}, temp or {}
    chip_temperature = _number(temp.get("Chip"))
    frequency_hz = _number(detail.get("Frequency"))
    return LegacyBoardData(
        position=position,
        hashrate=_hashrate(_mhs(dev)),
        board_temperature=_number(temp.get("Board")),
        # bosminer reports one chip temperature; asic-rs puts it in both fields.
        inlet_chip_temperature=chip_temperature,
        outlet_chip_temperature=chip_temperature,
        working_chips=_int(detail.get("Chips")),
        voltage=_number(detail.get("Voltage")),
        frequency=frequency_hz / 1_000_000 if frequency_hz is not None else None,
    )


def _mhs(row: dict[str, Any]) -> float | None:
    """Return the 1-minute hashrate in MH/s, or the closest average reported."""
    for key in ("MHS 1m", "MHS 5s", "MHS av"):
        if (value := _number(row.get(key))) is not None:
            return value
    return None


def _hashrate(mhs: float | None) -> HashRate | None:
    if mhs is None or mhs < 0:
        return None
    return HashRate(mhs / 1_000_000, HashRateUnit.TH)


def _rows(reply: dict[str, Any] | None, key: str) -> list[dict[str, Any]]:
    rows = (reply or {}).get(key)
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def _first(reply: dict[str, Any] | None, key: str) -> dict[str, Any]:
    rows = _rows(reply, key)
    return rows[0] if rows else {}


def _by_chain(reply: dict[str, Any] | None, key: str) -> dict[int, dict[str, Any]]:
    return {
        row["ID"]: row for row in _rows(reply, key) if isinstance(row.get("ID"), int)
    }


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _int(value: Any) -> int | None:
    number = _number(value)
    return int(number) if number is not None else None


def _bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None
