"""Privacy routing and local-model eligibility."""

from ipaddress import ip_address
from urllib.parse import urlparse

from household_agent.domain.enums import PrivacyClass
from household_agent.domain.schemas import ModelEndpoint, ModelRoutingDecision


class PrivacyRouter:
    def route(
        self,
        privacy_class: PrivacyClass,
        endpoints: list[ModelEndpoint],
        *,
        model_required: bool,
        allow_lan: bool = False,
        cloud_enabled: bool = False,
    ) -> ModelRoutingDecision:
        if privacy_class is PrivacyClass.NO_LLM_REQUIRED or not model_required:
            return ModelRoutingDecision(
                model_required=False, reason="deterministic handling selected"
            )
        if privacy_class is PrivacyClass.NEVER_EXPOSE_TO_MODEL:
            return ModelRoutingDecision(
                model_required=True, reason="data may never be exposed to a model", fail_closed=True
            )
        eligible = []
        for endpoint in endpoints:
            if not endpoint.enabled:
                continue
            location = self._location(endpoint.base_url)
            if privacy_class is PrivacyClass.LOCAL_ONLY and location != "loopback":
                continue
            if (
                privacy_class is PrivacyClass.LOCAL_NETWORK_ALLOWED
                and location == "lan"
                and not allow_lan
            ):
                continue
            if location == "external" and (
                not cloud_enabled
                or privacy_class
                not in {PrivacyClass.REDACTED_EXTERNAL_ALLOWED, PrivacyClass.EXTERNAL_ALLOWED}
            ):
                continue
            eligible.append(endpoint.id)
        return ModelRoutingDecision(
            model_required=True,
            eligible_endpoint_ids=eligible,
            fail_closed=not bool(eligible),
            reason="eligible local model selected"
            if eligible
            else "no privacy-eligible model endpoint",
        )

    @staticmethod
    def _location(url: str) -> str:
        hostname = urlparse(url).hostname
        if hostname in {"localhost", "127.0.0.1", "::1"}:
            return "loopback"
        try:
            return "lan" if ip_address(hostname or "").is_private else "external"
        except ValueError:
            return "external"
