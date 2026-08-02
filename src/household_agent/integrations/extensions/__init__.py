"""Safe custom-integration baselines."""

from household_agent.integrations.extensions.http import (
    DeclarativeHttpConnector,
    HttpConnectorManifest,
)

__all__ = ["DeclarativeHttpConnector", "HttpConnectorManifest"]
