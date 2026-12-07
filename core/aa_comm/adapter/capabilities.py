"""Capability evidence is independent from Fake test coverage."""
from enum import Enum


class CapabilityStatus(str, Enum):
    UNVERIFIED = 'unverified'


class DeviceCapabilities:
    single_read = CapabilityStatus.UNVERIFIED
    batch_read = CapabilityStatus.UNVERIFIED
    get_io = CapabilityStatus.UNVERIFIED
    mode_switch = CapabilityStatus.UNVERIFIED
    set_position = CapabilityStatus.UNVERIFIED
    action = CapabilityStatus.UNVERIFIED
