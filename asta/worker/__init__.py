"""
ASTA Worker Package
"""

from .egress import (
    EgressDecision,
    EgressPolicyValidator,
    NetworkPhase,
    TargetPolicy,
    check_ip_allowed,
    parse_and_normalize_url,
)
from .sandbox import (
    BaseSandbox,
    ExecutionRequest,
    ExecutionResult,
    MountSpec,
    NetworkPolicy,
    ResourceLimits,
    SandboxBackend,
    SandboxFactory,
)

try:
    from .docker_sandbox import DockerSandbox, resolve_docker_base_url
except ImportError:
    DockerSandbox = None
    resolve_docker_base_url = None

try:
    from .subprocess_sandbox import SubprocessSandbox
except ImportError:
    SubprocessSandbox = None

__all__ = [
    "SandboxBackend",
    "ResourceLimits",
    "NetworkPolicy",
    "MountSpec",
    "ExecutionRequest",
    "ExecutionResult",
    "BaseSandbox",
    "SandboxFactory",
    "NetworkPhase",
    "TargetPolicy",
    "EgressDecision",
    "EgressPolicyValidator",
    "parse_and_normalize_url",
    "check_ip_allowed",
]

if DockerSandbox:
    __all__.extend(["DockerSandbox", "resolve_docker_base_url"])
if SubprocessSandbox:
    __all__.append("SubprocessSandbox")
