"""Declarative sandbox requirements for future untrusted MCP processes."""

from pydantic import BaseModel, ConfigDict, Field


class SandboxProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    filesystem_read_only: bool = True
    writable_directories: tuple[str, ...] = ()
    network_destinations: tuple[str, ...] = ()
    maximum_memory_mb: int = Field(default=256, ge=32, le=4096)
    maximum_cpu_seconds: int = Field(default=30, ge=1, le=3600)
    maximum_processes: int = Field(default=4, ge=1, le=64)
    no_new_privileges: bool = True
    seccomp_required: bool = True


class SandboxCapabilityReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: str
    backend: str
    strong_isolation: bool
    limitations: list[str]


def local_sandbox_capability() -> SandboxCapabilityReport:
    return SandboxCapabilityReport(
        status="deferred",
        backend="none",
        strong_isolation=False,
        limitations=[
            "No kernel-enforced third-party skill sandbox is enabled.",
            "Only built-ins and reviewed declarative HTTP connectors may execute.",
            "MCP configuration is import/review-only in this backend pass.",
        ],
    )
