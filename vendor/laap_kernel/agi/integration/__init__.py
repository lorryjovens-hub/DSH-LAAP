"""Adapters to what surrounds the kernel: legacy LAAP modules and the WhaleMind bridge."""

from laap_kernel.agi.integration.legacy import LEGACY_ATTRIBUTES, LegacyAdapter, LegacyRegistry, attach_existing_agent
from laap_kernel.agi.integration.whale import WhaleMindAdapter

__all__ = [
    "LEGACY_ATTRIBUTES",
    "LegacyAdapter",
    "LegacyRegistry",
    "WhaleMindAdapter",
    "attach_existing_agent",
]
