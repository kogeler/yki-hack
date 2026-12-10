"""Stable shared-supply package facade."""

from yki.core.prefetch.models import SupplyTarget
from yki.core.prefetch.service import SharedSupplyService

__all__ = ["SharedSupplyService", "SupplyTarget"]
