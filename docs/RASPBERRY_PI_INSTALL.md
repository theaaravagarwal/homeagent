# Raspberry Pi Installation Baseline

This is the first physical-demo path, not yet a consumer appliance image. It targets Raspberry Pi
OS Lite 64-bit on a Pi 5 with 8 GB RAM. Pi 5/4 with 4 GB are supported, and a 64-bit Pi 3 with
roughly 1 GB RAM plus at least 8 GB free storage is accepted as an experimental control plane.
Heavy language and speaker models must remain on an explicitly approved LAN computer for the Pi 3
profile. Installation and updates will also be substantially slower than on a Pi 5.

The backend itself does not require Home Assistant or physical devices. It starts with SQLite, the
simulated home, deterministic commands, and the fake model, then lets us replace each simulator
with a real adapter incrementally.

## Why Raspberry Pi OS first

There are two legitimate deployment tracks:

1. **Physical development appliance now:** Raspberry Pi OS Lite 64-bit, Docker Compose, and the
   repository's systemd wrapper. This lets us test ARM, thermals, storage, networking, restarts,
   backups, USB audio, and LAN Home Assistant before publishing an image.
2. **Consumer/Home Assistant appliance later:** a signed image or Home Assistant OS app managed by
   Supervisor. The repository contains an experimental app skeleton, but publishing, updates,
   ingress authentication, and recovery still need physical validation.

Raspberry Pi documents headless Wi-Fi and SSH configuration in Raspberry Pi Imager's OS
customisation screen. Prefer Ethernet for the hub. Docker officially supports ARM64 Debian and
provides separate Raspberry Pi OS installation guidance. The installer intentionally does not
run Docker's convenience script or rewrite apt repositories on the user's behalf.

Primary references:

- [Raspberry Pi headless setup](https://www.raspberrypi.com/documentation/configuration/raspberry-pi.html#set-up-a-headless-raspberry-pi)
- [Docker Engine on Raspberry Pi OS](https://docs.docker.com/engine/install/raspberry-pi-os/)
- [Docker Compose plugin](https://docs.docker.com/compose/install/linux/)
- [Docker Engine ARM64 support on Debian](https://docs.docker.com/engine/install/debian/)

## Fresh-device flow

1. In Raspberry Pi Imager, select Raspberry Pi OS Lite **64-bit**. Configure a hostname, nondefault
   user, SSH public-key authentication, timezone, and Wi-Fi only if Ethernet is unavailable. The
   examples use hostname `raspi`. Never
   commit Wi-Fi or login credentials to this repository.
2. Boot the Pi and connect over SSH.
3. Install Git if the Lite image does not already have it, clone the public repository, and run
   the bootstrap:

   ```bash
   sudo apt-get update
   sudo apt-get install -y git
   git clone https://github.com/theaaravagarwal/homeagent.git
   cd homeagent
   ./install.sh
   ```

   With an interactive terminal, the script offers short numbered choices for same-LAN versus SSH
   tunnel access, remote Ollama versus later AI setup, a detected Ollama computer and installed
   model, and household/owner names. Ollama discovery makes bounded concurrent requests only to
   port 11434 on at most 256 private local-subnet addresses and accepts only a valid `/api/tags`
   response; it does not enumerate unrelated services. The SSH client's private IP remains a
   selectable fallback, while manual setup asks only for the computer IP and supplies Ollama's
   standard port. An unavailable model server does not block installation. A final summary is shown
   before system changes. `./install.sh --non-interactive` retains safe defaults for automation,
   with `--lan` as an explicit automation override.

   The script self-elevates, prints a privacy-safe hardware preflight, and installs Docker Engine
   plus Compose from Docker's signed Debian or Raspberry Pi OS apt repository as selected from the
   installed OS metadata. Debian 13/Trixie ARM64 is supported. It refuses to automatically remove
   conflicting container packages. It then installs the backend on loopback,
   initializes the root exactly once, and starts the systemd service. The root token is shown once:
   save it in a password manager and never paste it into chat, logs, shell history, or Git.
4. From WSL, keep the existing SSH session or open a tunnel. For the currently observed Pi address:

   ```bash
   ssh -L 8787:127.0.0.1:8787 aa@10.0.0.75
   ```

   Open `http://localhost:8787/docs`. Loopback preserves the current WebAuthn development origin
   and avoids sending bearer tokens over plain LAN HTTP.

`./install.sh --lan` safely creates the root on loopback before enabling trusted-LAN access. This
is an opt-in diagnostic mode, not public deployment. Docker-published ports can bypass some host
firewall rules, so do not router-port-forward 8787. Passkeys require a secure origin outside
loopback; use the SSH tunnel until local HTTPS and the consumer UI are implemented.

The lower-level `./scripts/install_pi.sh --check` remains available as a guaranteed non-mutating
preflight. `./scripts/install_pi.sh --install` expects Docker and does not initialize the root; it
exists for development and repair rather than the normal first-install path.

## What auto-detection does

Run either:

```bash
./scripts/install_pi.sh --check
uv run household-agent hardware detect
```

The standard-library probe detects the coarse Pi model/generation, ARM architecture, OS version,
RAM, free storage, root storage class, systemd, Docker/Compose, container context, and temperature
when the kernel exposes it. It selects a support profile and advertises the same safe diagnostics
through `/api/v1/hardware/status` for a future onboarding UI.

It intentionally never reads or returns hostname, username, IP address, MAC address, CPU/device
serial, disk UUID, voice data, or credentials. Detection cannot prove that a power supply, cooler,
microphone, radio, or network is reliable; those become explicit onboarding tests.

## Operations

```bash
sudo systemctl status household-agent-compose.service
sudo systemctl restart household-agent-compose.service
sudo docker compose --project-directory "$(pwd)" \
  --env-file /etc/household-agent/appliance.env \
  -f deploy/raspberry-pi/compose.yaml logs --tail 100
```

To update, first make an encrypted backup, review upstream changes, run `git pull`, rerun
`./scripts/install_pi.sh --check`, then restart the service. The service rebuilds the local image.
Production atomic upgrades and rollback slots remain future appliance work.

To remove the service while preserving the named data volume:

```bash
sudo ./scripts/install_pi.sh --remove-service
```

That removes the systemd unit and appliance environment file. It deliberately leaves the
`household-agent-data` Docker volume in place. Deleting household data is a separate destructive
operation and is not offered by this script.

## Model and Home Assistant evolution

The Pi install starts with the fake model and simulated home so startup never depends on a network
service. Deterministic controls work with no model. After the baseline is healthy:

- Point the model gateway at an Ollama server on a private LAN address, set
  `HOUSEHOLD_AGENT_MODEL_PROVIDER=ollama`, and explicitly enable LAN models. Do not run Qwen3 8B
  on the Pi by default. It cannot fit reliably on the observed 1 GB Pi 3 and should remain on the
  WSL computer or a stronger LAN host.
- Configure reviewed Home Assistant entity mappings and the REST/Event adapters. Home Assistant
  retains Matter, HomeKit, Zigbee, Thread, and Bluetooth ownership.
- Add a USB audio device first. Wake word, STT/TTS, and speaker matching remain separate providers;
  voice matching never becomes Level-4 authorization.

## Acceptance measurements on the first Pi

- Detector profile, 64-bit OS, actual RAM, and storage type.
- Cold boot to healthy API and restart recovery.
- Idle/load RSS, CPU, temperature, throttling, and power warnings.
- SQLite migration, WAL persistence, encrypted backup/restore, and abrupt-power-loss recovery.
- Ethernet and Wi-Fi latency; LAN Ollama and Home Assistant outage behavior.
- USB microphone enumeration, sample rate, clipping/noise, wake-word latency, and echo behavior.
- Full Scenarios A–H and the bounded soak command.

The installation is not production secure until authenticated consumer onboarding, local HTTPS,
signed/reproducible release images, automatic backups, update rollback, and physical recovery are
tested.
