"""GHOSTCAP v0.6 experimental contract scorer and runtime adapter."""
from .recorder import TraceRecorder
from .runtime import InstrumentedToolExecutor, ToolExecutionError
from .async_runtime import AsyncInstrumentedToolExecutor
from .authorization import ActionAuthorizationGate, AuthorizationDecision, ToolAuthorizationError
from .context_attestation import (
    create_signed_context_attestation,
    wrap_context_attestation,
)
from .scorer import SCHEMA_VERSION, evaluate

__all__ = [
    "SCHEMA_VERSION",
    "TraceRecorder",
    "InstrumentedToolExecutor",
    "AsyncInstrumentedToolExecutor",
    "ActionAuthorizationGate",
    "AuthorizationDecision",
    "ToolAuthorizationError",
    "create_signed_context_attestation",
    "wrap_context_attestation",
    "ToolExecutionError",
    "evaluate",
]
