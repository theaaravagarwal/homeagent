"""Static smoke check for Pi/container packaging baselines."""

from pathlib import Path


def main() -> None:
    required = [
        Path("Dockerfile"),
        Path("compose.yaml"),
        Path("deploy/systemd/household-agent.service"),
        Path("deploy/home-assistant-app/config.yaml"),
        Path("deploy/home-assistant-app/Dockerfile"),
        Path("deploy/home-assistant-app/rootfs/etc/services.d/household-agent/run"),
        Path("migrations/env.py"),
        Path("migrations/versions/0001_initial_initial_schema.py"),
        Path("migrations/versions/0002_identity_sessions.py"),
        Path("migrations/versions/0003_operational_lifecycle.py"),
        Path("migrations/versions/0004_passkey_step_up.py"),
        Path("src/household_agent/models/__init__.py"),
        Path("src/household_agent/models/gateway.py"),
    ]
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        raise SystemExit(f"missing packaging files: {missing}")
    dockerfile = Path("Dockerfile").read_text(encoding="utf-8")
    if "USER household-agent" not in dockerfile or "HEALTHCHECK" not in dockerfile:
        raise SystemExit("runtime container lacks non-root user or health check")
    if "COPY migrations ./migrations" not in dockerfile:
        raise SystemExit("runtime container would omit packaged database migrations")
    service = Path("deploy/systemd/household-agent.service").read_text(encoding="utf-8")
    if "StateDirectory=household-agent" not in service:
        raise SystemExit("systemd unit does not provision a writable state directory")
    ignores = Path(".gitignore").read_text(encoding="utf-8").splitlines()
    if "models/" in ignores:
        raise SystemExit("bare models/ ignore would omit the Python model-gateway package")
    print(f"packaging baseline ok ({len(required)} files)")


if __name__ == "__main__":
    main()
