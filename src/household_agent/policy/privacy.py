"""Privacy routing and local-model eligibility."""

from ipaddress import ip_address
from urllib.parse import urlparse

from household_agent.domain.enums import PrivacyClass
from household_agent.domain.schemas import ModelEndpoint, ModelRoutingDecision


class PrivacyRouter:
    MAX_ELIGIBLE_ENDPOINTS = 8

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
        eligible: list[tuple[int, str, ModelEndpoint]] = []
        allowed_locations = self._allowed_locations(
            privacy_class, allow_lan=allow_lan, cloud_enabled=cloud_enabled
        )
        for endpoint in endpoints[:100]:
            if not endpoint.enabled:
                continue
            location = self._location(endpoint.base_url)
            if location not in allowed_locations:
                continue
            if not self._endpoint_capable(endpoint, privacy_class, location):
                continue
            eligible.append(
                ({"loopback": 0, "lan": 1, "external": 2}[location], endpoint.name, endpoint)
            )
        eligible.sort(key=lambda item: (item[0], item[1], item[2].model_name))
        eligible_ids = [item[2].id for item in eligible[: self.MAX_ELIGIBLE_ENDPOINTS]]
        return ModelRoutingDecision(
            model_required=True,
            eligible_endpoint_ids=eligible_ids,
            selected_endpoint_id=eligible_ids[0] if eligible_ids else None,
            fail_closed=not bool(eligible_ids),
            reason=(
                "privacy-eligible model endpoint selected"
                if eligible_ids
                else "no privacy-eligible model endpoint"
            ),
        )

    @staticmethod
    def _allowed_locations(
        privacy_class: PrivacyClass, *, allow_lan: bool, cloud_enabled: bool
    ) -> set[str]:
        locations = {"loopback"}
        if privacy_class is not PrivacyClass.LOCAL_ONLY and allow_lan:
            locations.add("lan")
        if (
            privacy_class
            in {
                PrivacyClass.REDACTED_EXTERNAL_ALLOWED,
                PrivacyClass.EXTERNAL_ALLOWED,
            }
            and cloud_enabled
        ):
            locations.add("external")
        return locations

    @staticmethod
    def _endpoint_capable(endpoint: ModelEndpoint, requested: PrivacyClass, location: str) -> bool:
        capability = endpoint.privacy_capability
        if capability in {PrivacyClass.NO_LLM_REQUIRED, PrivacyClass.NEVER_EXPOSE_TO_MODEL}:
            return False
        if location == "loopback":
            return True
        if location == "lan":
            return capability in {
                PrivacyClass.LOCAL_NETWORK_ALLOWED,
                PrivacyClass.REDACTED_EXTERNAL_ALLOWED,
                PrivacyClass.EXTERNAL_ALLOWED,
            }
        if requested is PrivacyClass.REDACTED_EXTERNAL_ALLOWED:
            return capability in {
                PrivacyClass.REDACTED_EXTERNAL_ALLOWED,
                PrivacyClass.EXTERNAL_ALLOWED,
            }
        return capability is PrivacyClass.EXTERNAL_ALLOWED

    @staticmethod
    def _location(url: str) -> str:
        hostname = urlparse(url).hostname
        if hostname in {"localhost", "127.0.0.1", "::1"}:
            return "loopback"
        try:
            return "lan" if ip_address(hostname or "").is_private else "external"
        except ValueError:
            return "external"
