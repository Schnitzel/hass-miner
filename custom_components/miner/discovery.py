"""Network discovery for ASIC Miner."""

from __future__ import annotations

import asyncio
import ipaddress
import logging

from homeassistant import config_entries
from homeassistant.components.network import async_get_adapters
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from pyasic_rs import MinerFactory

from .const import DOMAIN
from .legacy_bosminer import async_get_legacy_miner

_LOGGER = logging.getLogger(__name__)
DISCOVERY_CONCURRENCY = 256
DEFAULT_SUBNET = "192.168.1.0/24"
# Hosts that asic-rs cannot identify get one more request on the RPC port, in
# case they run a Braiins OS+ release without GraphQL (see legacy_bosminer).
LEGACY_PROBE_CONCURRENCY = 64
LEGACY_CONNECT_TIMEOUT = 1.0  # seconds, the same as asic-rs's port check
# A /24 scans in seconds; a /16 takes most of an hour.
NEARBY_PREFIX = 24


async def _async_default_interface(
    hass: HomeAssistant,
) -> ipaddress.IPv4Interface | None:
    """Return the IPv4 address and prefix of Home Assistant's default adapter."""
    try:
        adapters = await async_get_adapters(hass)
        for adapter in adapters:
            if not adapter.get("default") or not adapter.get("ipv4"):
                continue
            ip_info = adapter["ipv4"][0]
            return ipaddress.IPv4Interface(
                f"{ip_info['address']}/{ip_info['network_prefix']}"
            )
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug(f"Could not determine the default network: {err}")
    return None


async def async_default_subnet(hass: HomeAssistant) -> str:
    """Return the IPv4 subnet of Home Assistant's default network adapter."""
    interface = await _async_default_interface(hass)
    return str(interface.network) if interface else DEFAULT_SUBNET


async def async_discovery_subnets(hass: HomeAssistant) -> list[str]:
    """Return the subnets to scan automatically, nearest first.

    On a network wider than a /24, Home Assistant's own /24 is scanned before
    the whole network, so miners next to it appear within seconds.
    """
    interface = await _async_default_interface(hass)
    if interface is None:
        return [DEFAULT_SUBNET]
    subnets = [str(interface.network)]
    if interface.network.prefixlen < NEARBY_PREFIX:
        nearby = ipaddress.IPv4Interface(f"{interface.ip}/{NEARBY_PREFIX}").network
        subnets.insert(0, str(nearby))
    return subnets


async def async_scan_subnet(subnet: str) -> dict[str, str]:
    """Scan a subnet and return supported miner IPs and display names."""
    discovered: dict[str, str] = {}
    probes: set[asyncio.Task[None]] = set()
    probe_slots = asyncio.Semaphore(LEGACY_PROBE_CONCURRENCY)

    async def probe_legacy(ip: str) -> None:
        try:
            miner = await async_get_legacy_miner(
                ip, connect_timeout=LEGACY_CONNECT_TIMEOUT
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug(f"Braiins OS+ RPC probe of {ip} failed: {err!r}")
            return
        finally:
            probe_slots.release()
        if miner is not None:
            discovered[ip] = f"{miner.make} {miner.model} ({ip})"

    factory = MinerFactory.from_subnet(subnet).with_concurrent_limit(
        DISCOVERY_CONCURRENCY
    )
    try:
        async for ip, miner in factory.scan_stream_with_ip():
            if miner is not None:
                discovered[str(ip)] = f"{miner.make} {miner.model} ({ip})"
                continue
            await probe_slots.acquire()
            task = asyncio.create_task(probe_legacy(str(ip)))
            probes.add(task)
            task.add_done_callback(probes.discard)
        await asyncio.gather(*probes)
    finally:
        for task in probes:
            task.cancel()
    return discovered


async def async_discover_miners(hass: HomeAssistant) -> None:
    """Scan the local network and start flows for unconfigured miners."""
    started: set[str] = set()
    for subnet in await async_discovery_subnets(hass):
        _LOGGER.debug(f"Scanning {subnet} for ASIC miners")
        try:
            discovered = await async_scan_subnet(subnet)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug(f"Automatic ASIC miner discovery failed on {subnet}: {err}")
            continue

        _LOGGER.debug(f"Found {len(discovered)} supported ASIC miner(s) on {subnet}")
        configured_hosts = {
            entry.data.get(CONF_HOST)
            for entry in hass.config_entries.async_entries(DOMAIN)
        }
        for host, title in discovered.items():
            if host in configured_hosts:
                _LOGGER.debug(f"Skipping configured ASIC miner at {host}")
                continue
            if host in started:
                continue
            started.add(host)
            _LOGGER.debug(f"Starting discovery flow for {title}")
            await hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": config_entries.SOURCE_INTEGRATION_DISCOVERY},
                data={CONF_HOST: host, "title": title},
            )
