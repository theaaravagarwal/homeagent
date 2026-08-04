"""Application dependency container."""

import asyncio
from pathlib import Path
from typing import TextIO
from uuid import UUID, uuid4

from household_agent.audit.service import AuditService
from household_agent.config import Settings
from household_agent.domain.enums import AuditEventType, PrivacyClass
from household_agent.domain.schemas import ModelEndpoint
from household_agent.hardware.onboarding import FakeSatelliteRegistry, hardware_provider_for_host
from household_agent.identity.service import IdentityService
from household_agent.identity.setup import HouseholdSetupService
from household_agent.integrations.calendar import (
    GOOGLE_CALENDAR_PROVIDER_ID,
    GOOGLE_CALENDAR_READONLY_SCOPE,
    GoogleCalendarProvider,
    SimulatorCalendarProvider,
)
from household_agent.integrations.contracts import CalendarProvider
from household_agent.integrations.extensions.manager import ExtensionManager
from household_agent.integrations.home_assistant.catalog import HomeAssistantCatalogSynchronizer
from household_agent.integrations.home_assistant.gateway import HomeAutomationGateway
from household_agent.integrations.home_assistant.rest import (
    HomeAssistantEntityMapping,
    HomeAssistantRestGateway,
    load_entity_mappings,
)
from household_agent.integrations.home_assistant.websocket import (
    HomeAssistantEventSubscriber,
    HomeAssistantStateEvent,
    StateEventHandler,
    websockets_connector,
)
from household_agent.integrations.hue.gateway import HueBridgeGateway
from household_agent.integrations.oauth.service import OAuthProviderManifest, OAuthService
from household_agent.integrations.personal import PersonalIntegrationService
from household_agent.logging import configure_logging
from household_agent.models.gateway import FakeModelProvider, ModelProvider, OllamaProvider
from household_agent.orchestration.events import DomainEvent, EventBus
from household_agent.orchestration.orchestrator import Orchestrator
from household_agent.orchestration.parser import DeterministicParser
from household_agent.persistence.backup import SQLiteBackupService
from household_agent.persistence.database import Database
from household_agent.policy.confirmation import ConfirmationService
from household_agent.policy.privacy import PrivacyRouter
from household_agent.policy.service import AuthorizationService
from household_agent.security.consent import ConsentService
from household_agent.security.passkeys import PasskeyService
from household_agent.security.redaction import Redactor
from household_agent.security.retention import RetentionService
from household_agent.security.rotation import KeyRotationService
from household_agent.security.secrets import (
    EnvironmentSecretProvider,
    LocalKeyProvider,
    LocalKeyRingProvider,
)
from household_agent.simulation.home import SimulatedHomeGateway
from household_agent.simulation.seed import DemoSeeder
from household_agent.skills.builtin import built_in_manifests
from household_agent.skills.manifest import SkillRegistry
from household_agent.tools.registry import ToolRegistry, build_builtin_registry
from household_agent.voice.service import SpeechBrainSpeakerEncoder, VoiceIdentityService


class Container:
    def __init__(
        self,
        settings: Settings,
        *,
        model: ModelProvider | None = None,
        log_stream: TextIO | None = None,
    ) -> None:
        self.settings = settings
        configure_logging(settings.log_level, settings.log_json, stream=log_stream)
        self.database = Database(settings.database_url)
        self.redactor = Redactor()
        state_path = Path(settings.state_directory)
        key_path = state_path / "master.key"
        self.keys = (
            LocalKeyProvider.from_base64(settings.master_key)
            if settings.master_key
            else LocalKeyRingProvider.load_or_create(
                state_path / "master-keyring.json", legacy_path=key_path
            )
        )
        self.key_rotation = (
            KeyRotationService(self.database, self.keys)
            if isinstance(self.keys, LocalKeyRingProvider)
            else None
        )
        self.retention = RetentionService(
            self.database,
            revoked_credential_days=settings.revoked_credential_retention_days,
        )
        self.backups = SQLiteBackupService(settings.database_url, self.keys)
        self.secrets = EnvironmentSecretProvider()
        self.events = EventBus()
        self.audit = AuditService(self.database, self.redactor)
        self.identity = IdentityService(self.database)
        self.setup = HouseholdSetupService(self.database)
        self.registry: ToolRegistry = build_builtin_registry()
        self.skills = SkillRegistry(self.registry)
        for manifest in built_in_manifests(self.registry):
            self.skills.record_builtin(manifest)
        self.extensions = ExtensionManager(self.database, self.skills, self.secrets, self.redactor)
        self.policy = AuthorizationService(self.database)
        self.privacy = PrivacyRouter()
        self.confirmations = ConfirmationService(
            self.database, ttl_seconds=settings.confirmation_ttl_seconds
        )
        self.passkeys = PasskeyService(
            self.database,
            rp_id=settings.webauthn_rp_id,
            rp_name=settings.webauthn_rp_name,
            allowed_origins=settings.webauthn_allowed_origins,
            challenge_ttl_seconds=settings.passkey_challenge_ttl_seconds,
        )
        self.home: HomeAutomationGateway
        self.home_mappings: list[HomeAssistantEntityMapping] = []
        self.home_catalog: HomeAssistantCatalogSynchronizer | HueBridgeGateway | None = None
        self.home_events: HomeAssistantEventSubscriber | None = None
        self._home_event_stop = asyncio.Event()
        self._home_event_task: asyncio.Task[None] | None = None
        if settings.home_gateway == "home_assistant":
            # Settings validation guarantees these values for this explicit profile.
            assert settings.home_assistant_url is not None
            assert settings.home_assistant_token is not None
            self.home_mappings = (
                load_entity_mappings(settings.home_assistant_mapping_file)
                if settings.home_assistant_mapping_file
                else []
            )
            self.home = HomeAssistantRestGateway(
                settings.home_assistant_url,
                settings.home_assistant_token,
                mappings=self.home_mappings,
            )
            self.home_catalog = HomeAssistantCatalogSynchronizer(self.database, self.home_mappings)
            if settings.home_assistant_events_enabled:
                self.home_events = HomeAssistantEventSubscriber(
                    settings.home_assistant_url,
                    settings.home_assistant_token,
                    connector=websockets_connector,
                )
        elif settings.home_gateway == "hue":
            assert settings.hue_bridge_url is not None
            assert settings.hue_application_key is not None
            hue = HueBridgeGateway(
                self.database,
                self.events,
                settings.hue_bridge_url,
                settings.hue_application_key,
            )
            self.home = hue
            self.home_catalog = hue
        else:
            self.home = SimulatedHomeGateway(self.database, self.events)
        speaker_encoder = (
            SpeechBrainSpeakerEncoder(
                model_source=settings.voice_speechbrain_model,
                cache_directory=settings.voice_model_cache_directory,
            )
            if settings.voice_speaker_provider == "speechbrain"
            else None
        )
        self.voice = VoiceIdentityService(
            self.database, self.keys, self.audit, encoder=speaker_encoder
        )
        self.oauth = OAuthService(self.database, self.keys)
        self.calendar: CalendarProvider
        if settings.calendar_provider == "google":
            assert settings.google_calendar_client_id is not None
            self.calendar = GoogleCalendarProvider(
                self.oauth,
                OAuthProviderManifest(
                    id=GOOGLE_CALENDAR_PROVIDER_ID,
                    authorization_endpoint="https://accounts.google.com/o/oauth2/v2/auth",
                    token_endpoint="https://oauth2.googleapis.com/token",  # noqa: S106 - OAuth URL
                    client_id=settings.google_calendar_client_id,
                    scopes=(GOOGLE_CALENDAR_READONLY_SCOPE,),
                ),
                time_zone=settings.google_calendar_time_zone,
            )
        else:
            self.calendar = SimulatorCalendarProvider(self.database)
        self.personal = PersonalIntegrationService(self.database, self.calendar)
        self.consent = ConsentService(self.database)
        self.hardware = hardware_provider_for_host()
        self.satellites = FakeSatelliteRegistry()
        self.model = model or self._model_provider(settings)
        self.model_endpoint = ModelEndpoint(
            id=uuid4(),
            name=settings.model_provider,
            provider=settings.model_provider,
            base_url=settings.ollama_url,
            model_name=settings.model_name,
            privacy_capability=(
                PrivacyClass.LOCAL_NETWORK_ALLOWED
                if settings.allow_lan_models
                else PrivacyClass.LOCAL_ONLY
            ),
            enabled=True,
        )
        self.orchestrator = Orchestrator(
            self.database,
            self.identity,
            self.registry,
            DeterministicParser(),
            self.policy,
            self.privacy,
            self.confirmations,
            self.audit,
            self.home,
            self.personal,
            self.model,
            self.model_endpoint,
            self.skills,
            allow_lan_models=settings.allow_lan_models,
        )
        self.seeder = DemoSeeder(self.database)

    async def initialize(self) -> None:
        await self.database.ensure_schema(auto_migrate=self.settings.database_auto_migrate)
        if self.home_catalog is not None:
            sync = await self.home_catalog.synchronize_configured_household()
            if sync.household_id is not None and (
                sync.rooms_created
                or sync.rooms_updated
                or sync.devices_created
                or sync.devices_updated
            ):
                await self.audit.append(
                    sync.household_id,
                    AuditEventType.CONFIG_CHANGED,
                    detail={"home_catalog": sync.model_dump(mode="json")},
                )
            if self.home_events is not None and sync.household_id is not None:
                self._home_event_stop.clear()
                self._home_event_task = asyncio.create_task(
                    self.home_events.run(
                        self._home_assistant_event_handler(sync.household_id),
                        self._home_event_stop,
                    ),
                    name="home-assistant-state-events",
                )
        if self.settings.custom_http_integrations_enabled:
            await self.extensions.load_enabled()

    async def close(self) -> None:
        self._home_event_stop.set()
        if self._home_event_task is not None:
            self._home_event_task.cancel()
            await asyncio.gather(self._home_event_task, return_exceptions=True)
            self._home_event_task = None
        await self.extensions.close()
        if isinstance(self.calendar, GoogleCalendarProvider):
            await self.calendar.close()
        await self.database.close()

    def _home_assistant_event_handler(self, household_id: UUID) -> StateEventHandler:
        async def handle(event: HomeAssistantStateEvent) -> None:
            if not isinstance(self.home, HomeAssistantRestGateway):
                return
            if not self.home.apply_state_event(event.entity_id, event.new_state):
                return
            mapping = self.home.mapping_for_entity(event.entity_id)
            if mapping is None:
                return
            await self.events.publish(
                DomainEvent(
                    type="device_state_changed",
                    household_id=household_id,
                    data={
                        "device_id": str(mapping.device_id),
                        "source": "home_assistant",
                    },
                )
            )

        return handle

    @staticmethod
    def _model_provider(settings: Settings) -> ModelProvider:
        if settings.model_provider == "fake":
            return FakeModelProvider()
        return OllamaProvider(
            settings.ollama_url,
            settings.model_name,
            settings.model_timeout_seconds,
            max_output_tokens=settings.model_max_output_tokens,
            keep_alive=settings.ollama_keep_alive,
            thinking=settings.ollama_thinking,
        )
