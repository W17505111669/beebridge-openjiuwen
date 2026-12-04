"""Step 4：蜂桥 4.0 全局统一异常体系与错误码枚举。"""
from __future__ import annotations

from enum import Enum
from typing import Any, Dict, Optional


class ErrorCode(str, Enum):
    AMBIGUITY_HALT = "BB_E001_AMBIGUITY_HALT"
    LOCATOR_NOT_FOUND = "BB_E002_LOCATOR_NOT_FOUND"
    INVARIANT_VIOLATION = "BB_E003_INVARIANT_VIOLATION"
    RECONCILIATION_FAILED = "BB_E004_RECONCILIATION_FAILED"
    HIGH_RISK_APPROVAL_REQUIRED = "BB_E005_HIGH_RISK_APPROVAL"
    SAGA_COMPENSATION_TRIGGERED = "BB_E006_SAGA_COMPENSATED"
    SECRET_LEAK_BLOCKED = "BB_E007_SECRET_LEAK_BLOCKED"
    CONFIGURATION_ERROR = "BB_E008_CONFIGURATION_ERROR"
    MODEL_OUTPUT_INVALID = "BB_E009_MODEL_OUTPUT_INVALID"


class BeeBridgeError(Exception):
    def __init__(self, message: str, code: ErrorCode, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}


class AmbiguityHaltError(BeeBridgeError):
    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message, ErrorCode.AMBIGUITY_HALT, details)


class LocatorNotFoundError(BeeBridgeError):
    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message, ErrorCode.LOCATOR_NOT_FOUND, details)


class InvariantViolationError(BeeBridgeError):
    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message, ErrorCode.INVARIANT_VIOLATION, details)


class ReconciliationFailedError(BeeBridgeError):
    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message, ErrorCode.RECONCILIATION_FAILED, details)


class HighRiskApprovalRequiredError(BeeBridgeError):
    def __init__(self, message: str, interrupt_id: str, details: Optional[Dict[str, Any]] = None) -> None:
        merged = dict(details or {})
        merged["interrupt_id"] = interrupt_id
        super().__init__(message, ErrorCode.HIGH_RISK_APPROVAL_REQUIRED, merged)
        self.interrupt_id = interrupt_id


class SagaCompensationTriggeredError(BeeBridgeError):
    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message, ErrorCode.SAGA_COMPENSATION_TRIGGERED, details)


class SecretLeakError(BeeBridgeError):
    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message, ErrorCode.SECRET_LEAK_BLOCKED, details)


class ConfigurationError(BeeBridgeError):
    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message, ErrorCode.CONFIGURATION_ERROR, details)


class ModelOutputInvalidError(BeeBridgeError):
    def __init__(self, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message, ErrorCode.MODEL_OUTPUT_INVALID, details)
