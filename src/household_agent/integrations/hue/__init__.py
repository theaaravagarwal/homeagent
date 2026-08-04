"""Constrained local Philips Hue bridge integration.

This integration intentionally exposes only Hue lights through the existing typed home tools.
It does not change HomeKit/Matter pairing or contact a cloud service.
"""

from household_agent.integrations.hue.gateway import HueBridgeGateway

__all__ = ["HueBridgeGateway"]
