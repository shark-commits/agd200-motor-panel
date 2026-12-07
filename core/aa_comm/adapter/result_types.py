"""Results distinguish transport, controller response and physical verification."""
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class ReadResult:
    success: bool
    value: Optional[float]
    raw_response: str
    error: Optional[str]


@dataclass(frozen=True)
class ActionResult:
    success: Optional[bool]
    raw_response: str
    error_code: Optional[str]
    confirmed: bool
    transport_success: Optional[bool]
    controller_accepted: Optional[bool]
