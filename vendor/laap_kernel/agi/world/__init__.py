"""World model adapter: an external world model is an advisor, never a second state source."""

from laap_kernel.agi.world.adapter import NullWorldModel, WorldAdapter

__all__ = ["NullWorldModel", "WorldAdapter"]
