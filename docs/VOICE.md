# Voice-Ready Backend Baseline

Voice is an identity signal and input transport, never the Level 4 authorization factor. The
hardware-free backend can validate bounded prerecorded WAV files, run a deterministic wake/STT/
speaker pipeline in tests, enroll encrypted speaker profiles, and automatically select the likely
household member. It does not claim that the deterministic encoder recognizes real voices.

## Contracts available now

- `AudioSource`, `WakeWordDetector`, `SpeechToTextProvider`, `TextToSpeechProvider`,
  `SpeakerEncoder`, and `TrustedDeviceVerifier` protocols.
- Strict signed-16-bit PCM validation and bounded uncompressed PCM WAV decoding using Python's
  standard-library [`wave`](https://docs.python.org/3/library/wave.html) module.
- `VoiceTurnProcessor`, which separates wake detection, transcript, and speaker match and never
  contains raw audio in its result.
- Fake wake/STT providers and a deterministic speaker encoder for offline tests.
- AES-GCM encryption at rest for speaker templates with household/user associated data.
- Unknown and ambiguous speaker results; matches provide only medium assurance.
- Profile replacement, logical deletion, and encrypted export/import using a separate 256-bit
  export key.

Home Assistant's voice architecture likewise models wake word, speech-to-text, intent, and
text-to-speech as stages rather than one authority decision; see the official
[Assist pipeline documentation](https://developers.home-assistant.io/docs/voice/pipelines/).

## Local WAV checks

```bash
uv run household-agent voice inspect-wav ./sample.wav
uv run household-agent voice identify-wav ./sample.wav
```

Only mono/stereo uncompressed 16-bit PCM is accepted. The decoder validates encoded size, decoded
size, frame alignment, sample rate, channels, truncation, and duration before processing. It reads
no arbitrary codec plugins and retains no WAV or PCM data after the request/command completes.

## Profile portability

`POST /api/v1/voice/profiles/{user_id}/export` accepts a URL-safe base64 32-byte export key. The
backend decrypts the local template only in process, binds identity/provider/threshold/timestamp as
AES-GCM associated data, and returns a ciphertext bundle. The key is neither persisted nor
returned. Keep the key separately from the bundle.

`POST /api/v1/voice/profiles/{user_id}/import` requires the same key, exact household/user,
compatible provider/dimensions, authenticated metadata, and renewed explicit consent. A normal
member can operate only on their own profile. The unique household root may export another
member's profile, but that privacy crossing receives a dedicated audit event; superusers cannot.

The export endpoint is a development data-portability baseline, not a consumer recovery design.
A production UI should generate/store the export key in the trusted client or seal the bundle to a
client-held public key.

## Residual limitations

- The deterministic encoder is reproducible hashing, not biometric inference.
- SpeechBrain is only an optional dependency/readiness placeholder; no model is selected or
  downloaded.
- No microphone, acoustic echo cancellation, wake-word engine, STT model, TTS engine, or satellite
  transport is active.
- Recordings, synthesis, noise, twins/similar voices, and replay attacks remain relevant. Voice
  alone cannot unlock, disarm, purchase, reveal credentials, or approve another Level 4 action.
- SQLite deletion is logical. Encrypted historical ciphertext may remain in WAL pages, filesystem
  snapshots, or backups until their retention lifecycle removes it.
- Thresholds and ambiguity margins require measurement on the final microphones, rooms, speakers,
  and ARM inference provider.
