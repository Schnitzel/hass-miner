"""Constants for the ASIC Miner integration."""

DOMAIN = "miner"

CONF_SCAN_INTERVAL = "scan_interval"
CONF_BACKGROUND_SCAN = "background_scan"

DEFAULT_BACKGROUND_SCAN = True
DEFAULT_SCAN_INTERVAL = 30  # seconds
MIN_SCAN_INTERVAL = 10  # seconds
MAX_SCAN_INTERVAL = 600  # seconds
