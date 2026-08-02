"""MCP import/review baseline; discovery never grants execution authority."""

import hashlib
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class McpServerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,39}$")
    transport: Literal["stdio", "streamable-http"]
    command: str | None = None
    arguments: list[str] = Field(default_factory=list, max_length=30)
    url: str | None = None
    environment_secret_references: dict[str, str] = Field(default_factory=dict)
    reviewed: bool = False
    enabled: bool = False

    @field_validator("arguments")
    @classmethod
    def bounded_arguments(cls, values: list[str]) -> list[str]:
        if any(len(value) > 500 or "\x00" in value for value in values):
            raise ValueError("MCP process argument is invalid")
        return values

    @model_validator(mode="after")
    def transport_fields(self) -> "McpServerConfig":
        if self.transport == "stdio":
            if not self.command or self.url:
                raise ValueError("stdio MCP requires a command and no URL")
            if "/" in self.command or "\\" in self.command:
                raise ValueError("MCP commands must be resolved from an administrator allowlist")
        elif not self.url or self.command:
            raise ValueError("streamable HTTP MCP requires a URL and no command")
        if self.enabled and not self.reviewed:
            raise ValueError("an MCP server must be reviewed before it is enabled")
        return self

    def digest(self) -> str:
        value = self.model_dump(mode="json", exclude={"enabled"})
        return hashlib.sha256(
            json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()


class McpToolCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    server_id: str
    remote_name: str
    description: str
    input_schema: dict[str, object]
    schema_digest: str
    status: Literal["needs_review"] = "needs_review"


class McpReviewGateway:
    """Normalizes discovery data but intentionally has no execute method."""

    @staticmethod
    def import_candidate(
        server_id: str, name: str, description: str, input_schema: dict[str, object]
    ) -> McpToolCandidate:
        canonical = json.dumps(input_schema, sort_keys=True, separators=(",", ":")).encode()
        return McpToolCandidate(
            server_id=server_id,
            remote_name=name,
            description=description[:500],
            input_schema=input_schema,
            schema_digest=hashlib.sha256(canonical).hexdigest(),
        )
