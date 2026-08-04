# Architecture Decisions and Sources

Sources were rechecked against primary/official documentation on 2026-08-02. They inform the
architecture; they are not claims that deferred physical/provider integrations have been tested.

1. **Home Assistant is the future device substrate.** Its official REST API uses bearer-authenticated
   JSON and its WebSocket API supports authenticated event subscriptions. The backend therefore
   exposes constrained internal operations rather than raw administrator services.
2. **Models propose; policy executes.** NIST describes indirect prompt injection/agent hijacking as
   malicious instructions embedded in ingested data. OWASP recommends least privilege and human or
   policy approval for high-risk actions. Authorization is therefore outside prompts.
3. **Root and superuser differ.** Several people can receive convenient full household control,
   while one root retains audited break-glass access to another member's private data.
4. **Voice is automatic identity evidence.** Home Assistant's official voice pipeline separates
   wake word, STT, intent, and TTS. Speaker matching is an additional local evidence provider, not
   Level-4 authentication.
5. **Pi-class base, optional inference.** The base package excludes ML frameworks; the Pi is the
   authority/control plane and may route heavier inference to an opted-in LAN endpoint.
6. **MCP is interoperability metadata, not local authorization.** MCP uses JSON Schema and its
   security guidance emphasizes scoped authorization and secure token handling. Imported metadata
   is reviewed and reclassified locally; execution waits for a strong sandbox.
7. **OAuth uses Authorization Code + PKCE.** RFC 9700 requires PKCE for public clients and recommends
   it broadly. Provider tokens remain inside the connector/credential layer.
8. **Matter and HomeKit need separate onboarding.** Home Assistant documents Matter multi-fabric
   sharing. HomeKit Device and HomeKit Bridge are separate controller/bridge paths and can require
   re-pairing, so the onboarding baseline does not promise Apple Home database import.
9. **Bluetooth reach is a Home Assistant concern.** Official Home Assistant documentation supports
   remote adapters/ESPHome proxies, so the butler backend records topology/health rather than
   owning radio drivers.
10. **Alembic, not ORM `create_all`, owns durable schema evolution.** The initial revision contains
    explicit frozen operations, is packaged into wheels/images, and is checked against current ORM
    metadata. This prevents future model changes from silently rewriting migration history.
11. **Backups are encrypted restore-to-new artifacts.** Online SQLite snapshots handle WAL safely;
    AES-GCM binds the header and database; restore refuses overwrites. In-place recovery and key
    escrow are operationally riskier and remain deferred until a tested appliance workflow exists.
12. **CI separates portable Python gates from ARM64 construction.** The quality job runs offline-
    capable tests, migration drift, scenarios, and wheel smoke checks. A QEMU/buildx job proves the
    base control-plane image can be constructed for ARM64; actual Pi performance remains a hardware
    measurement, not a CI claim.
13. **Trusted assurance is a three-way persisted binding.** A bearer claim alone cannot elevate an
    actor. Token, revocable session, and registered device must agree on household and user. Voice
    remains medium assurance, and future passkey/trusted-phone providers can replace the local
    provisioning ceremony without changing policy semantics.
14. **WebSocket URLs never carry credentials.** Non-browser clients use the Authorization header;
    browsers use a bounded first authentication frame. This avoids routine URL/access-log leakage,
    while TLS and future proactive revocation notification remain deployment work.
15. **Resource grounding is reference data, not authority.** Actor-visible opaque IDs/slugs reduce
    hallucination, while names are untrusted and injection-annotated. The policy pipeline resolves
    and reauthorizes every proposed argument after inference.
16. **Model choice is measured with proposal-only regression cases.** The versioned 84-case corpus
    compares category quality and latency without granting execution authority. The harness stores
    digests and executes no tool; it is not a security proof.
17. **Home Assistant discovery is inventory, not authority.** Only a reviewed local mapping can
    materialize an entity as a policy resource. Unmapped discovery is diagnostic and service calls
    remain a fixed allowlist. Live events are an optional extra to keep the base ARM image smaller.
18. **Voice stages stay replaceable and non-authoritative.** PCM/WAV decoding, wake word, STT,
    speaker matching, and trusted-device proof are distinct contracts. Profile exports are
    re-encrypted with a caller-held key; actual biometric/provider selection awaits hardware
    measurements, and speaker output remains below trusted-device assurance.
19. **Key rotation retains readability before pruning.** A staged version is persisted before
    transactional record re-encryption and activated afterward. Old versions remain available for
    backups; pruning is a separate future ceremony because premature removal is destructive.
20. **Operational metrics avoid identity dimensions.** Route templates and status classes provide
    useful latency/error evidence without household, user, session, concrete path ID, or text labels.
21. **Passkeys provide action-scoped step-up, not blanket login authority.** WebAuthn ceremonies
    bind the RP ID, allowed loopback origin, actor, credential, confirmation ID, and immutable
    action hash. Challenges are expiring and one-use; voice remains only medium assurance.
22. **Google Calendar begins read-only and per-user.** The adapter uses the narrow events-readonly
    scope, a fixed Google API origin, bounded pagination, and one token refresh/retry. Calendar
    writes remain unavailable until a separate confirmation-gated provider is designed.
23. **A real voice encoder remains optional.** The reviewed SpeechBrain ECAPA model proves the
    contract on this x86-64 machine, but its roughly 805 MiB peak process RSS means the base package
    cannot depend on it and ARM selection remains measurement-driven.
24. **Home Assistant compatibility gets an isolated protocol lab.** A pinned synthetic container
    on loopback can validate authentication, mapped REST services, WebSocket subscription, and
    reconnect without discovering or controlling household hardware.
25. **Model qualification is category-gated.** Qwen3 8B's 84-case run retained perfect injection
    and high-risk no-action behavior but missed several specialist reads, so it remains an
    unqualified fallback despite strong safety categories. Deterministic handlers stay primary.
26. **The first Pi proof uses Raspberry Pi OS plus a reviewed container installer.** This exercises
    ARM, storage, thermals, USB, systemd, and networking before freezing a consumer image. The
    preflight is dependency-free and identifier-safe; installation is loopback-only unless LAN
    exposure is explicitly selected. Home Assistant OS packaging remains a second deployment path.
27. **Pi 5/8 GB is the recommended control plane, not the default model server.** Official Pi power,
    cooling, and storage components reduce avoidable hardware variables. Speech-to-Phrase/Piper can
    be Pi-local, while open-ended STT, speaker encoders, and Qwen remain LAN candidates until ARM
    measurements justify local use.
28. **A 64-bit Pi 3/1 GB is an experimental control-plane floor.** The observed first physical
    board has about 905 MiB usable RAM and 11 GB free microSD space. The base backend's measured
    WSL process RSS suggests the deterministic API can fit, but Docker build time, thermal behavior,
    microSD durability, and ARM runtime memory remain unverified. The installer accepts this board
    while keeping Ollama and heavy voice ML off-device and retaining Pi 5/8 GB as the recommendation.

Primary references:

- [Home Assistant REST API](https://developers.home-assistant.io/docs/api/rest/)
- [Home Assistant WebSocket API](https://developers.home-assistant.io/docs/api/websocket/)
- [Home Assistant authentication API](https://developers.home-assistant.io/docs/auth_api/)
- [Pinned Home Assistant 2026.7.4 onboarding implementation](https://github.com/home-assistant/core/blob/2026.7.4/homeassistant/components/onboarding/views.py)
- [Home Assistant Assist pipelines](https://developers.home-assistant.io/docs/voice/pipelines/)
- [Home Assistant Matter integration](https://www.home-assistant.io/integrations/matter)
- [Home Assistant HomeKit Device](https://www.home-assistant.io/integrations/homekit_controller)
- [Home Assistant HomeKit Bridge](https://www.home-assistant.io/integrations/homekit/)
- [Home Assistant Bluetooth and remote adapters](https://www.home-assistant.io/integrations/bluetooth)
- [MCP specification overview](https://modelcontextprotocol.io/specification/2025-11-25/basic)
- [MCP security best practices](https://modelcontextprotocol.io/docs/tutorials/security/security_best_practices)
- [NIST agent hijacking evaluation](https://www.nist.gov/news-events/news/2025/01/technical-blog-strengthening-ai-agent-hijacking-evaluations)
- [NIST prompt-injection definition](https://csrc.nist.gov/glossary/term/prompt_injection)
- [OWASP Top 10 for Agentic Applications](https://genai.owasp.org/)
- [OWASP LLM01:2025 Prompt Injection](https://genai.owasp.org/llmrisk/llm01-prompt-injection/)
- [RFC 7636: Proof Key for Code Exchange](https://www.rfc-editor.org/rfc/rfc7636)
- [RFC 9700: OAuth 2.0 Security Best Current Practice](https://www.rfc-editor.org/rfc/rfc9700.html)
- [WebAuthn Level 3](https://www.w3.org/TR/webauthn-3/)
- [py_webauthn registration](https://duo-labs.github.io/py_webauthn/registration.html)
- [Google OAuth for installed apps](https://developers.google.com/identity/protocols/oauth2/native-app)
- [Google Calendar authorization scopes](https://developers.google.com/workspace/calendar/api/auth)
- [SpeechBrain ECAPA VoxCeleb model card](https://huggingface.co/speechbrain/spkrec-ecapa-voxceleb)
- [Docker multi-platform builds](https://docs.docker.com/build/building/multi-platform/)
- [Raspberry Pi headless setup](https://www.raspberrypi.com/documentation/configuration/raspberry-pi.html#set-up-a-headless-raspberry-pi)
- [Raspberry Pi 5](https://www.raspberrypi.com/products/raspberry-pi-5/)
- [Raspberry Pi 27 W USB-C power supply](https://www.raspberrypi.com/products/27w-power-supply/)
- [Raspberry Pi M.2 HAT+](https://www.raspberrypi.com/documentation/accessories/m2-hat-plus.html)
- [Raspberry Pi SSD Kit](https://www.raspberrypi.com/products/ssd-kit/)
- [Docker Engine on Raspberry Pi OS](https://docs.docker.com/engine/install/raspberry-pi-os/)
- [Home Assistant local voice pipeline](https://www.home-assistant.io/voice_control/voice_remote_local_assistant/)
- [Home Assistant Voice Preview Edition](https://www.home-assistant.io/voice-pe/)
- [Seeed ReSpeaker USB microphone documentation](https://wiki.seeedstudio.com/ReSpeaker-USB-Mic-Array/)
