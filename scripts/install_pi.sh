#!/usr/bin/env bash
# Reviewable Raspberry Pi OS installer for the Household Agent control plane.
set -euo pipefail

readonly SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
readonly REPO_DIR="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
readonly COMPOSE_FILE="${REPO_DIR}/deploy/raspberry-pi/compose.yaml"
readonly CONFIG_DIR="/etc/household-agent"
readonly ENV_FILE="${CONFIG_DIR}/appliance.env"
readonly UNIT_FILE="/etc/systemd/system/household-agent-compose.service"

operation="check"
bind_address="127.0.0.1"
allow_unsupported="false"
model_provider="${HOMEAGENT_INSTALL_MODEL_PROVIDER:-fake}"
model_name="${HOMEAGENT_INSTALL_MODEL_NAME:-qwen3:8b}"
ollama_url="${HOMEAGENT_INSTALL_OLLAMA_URL:-http://127.0.0.1:11434}"
allow_lan_models="${HOMEAGENT_INSTALL_ALLOW_LAN_MODELS:-false}"
trusted_lan_root_access="${HOMEAGENT_INSTALL_TRUSTED_LAN_ROOT_ACCESS:-false}"

usage() {
  printf '%s\n' \
    'Usage: scripts/install_pi.sh [--check | --install | --remove-service] [options]' \
    '' \
    '  --check              Print privacy-safe hardware/preflight data; change nothing (default).' \
    '  --install            Install and start a systemd-managed Docker Compose service.' \
    '  --remove-service     Remove only the service/config; preserve Docker volume data.' \
    '  --lan                Explicitly expose port 8787 on the trusted LAN.' \
    '  --allow-unsupported  Continue on non-recommended hardware (development only).' \
    '  --help               Show this help.'
}

while (($#)); do
  case "$1" in
    --check) operation="check" ;;
    --install) operation="install" ;;
    --remove-service) operation="remove" ;;
    --lan) bind_address="0.0.0.0" ;;
    --allow-unsupported) allow_unsupported="true" ;;
    --help|-h) usage; exit 0 ;;
    *) printf 'Unknown option: %s\n' "$1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done

run_probe() {
  PYTHONPATH="${REPO_DIR}/src" python3 -m household_agent.hardware.probe "$@"
}

if [[ "${operation}" == "check" ]]; then
  run_probe
  printf '\nPreflight only: no system state was changed.\n'
  exit 0
fi

if [[ "${EUID}" -ne 0 ]]; then
  printf 'This operation writes systemd configuration; rerun it with sudo.\n' >&2
  exit 1
fi

if [[ "${operation}" == "remove" ]]; then
  if [[ -e "${UNIT_FILE}" ]]; then
    systemctl disable --now household-agent-compose.service || true
    rm -f -- "${UNIT_FILE}"
    systemctl daemon-reload
  fi
  rm -f -- "${ENV_FILE}"
  printf '%s\n' \
    'Household Agent service configuration was removed.' \
    'The household-agent-data Docker volume was preserved.'
  exit 0
fi

if [[ ! -f "${COMPOSE_FILE}" || ! -f "${REPO_DIR}/pyproject.toml" ]]; then
  printf 'Run this installer from a complete Household Agent Git checkout.\n' >&2
  exit 1
fi
if [[ ! "${REPO_DIR}" =~ ^/[A-Za-z0-9._/-]+$ ]]; then
  printf 'The initial systemd installer requires a simple absolute checkout path.\n' >&2
  exit 1
fi
if [[ "${model_provider}" != "fake" && "${model_provider}" != "ollama" ]]; then
  printf 'The selected model provider is invalid.\n' >&2
  exit 2
fi
if [[ ! "${model_name}" =~ ^[A-Za-z0-9_.:/-]{1,120}$ ]]; then
  printf 'The selected model name is invalid.\n' >&2
  exit 2
fi
if [[ ! "${ollama_url}" =~ ^http://[A-Za-z0-9.:-]+(:[0-9]{1,5})?$ ]]; then
  printf 'The selected Ollama address is invalid.\n' >&2
  exit 2
fi
if [[ "${allow_lan_models}" != "true" && "${allow_lan_models}" != "false" ]]; then
  printf 'The LAN-model setting is invalid.\n' >&2
  exit 2
fi
if [[ "${trusted_lan_root_access}" != "true" && "${trusted_lan_root_access}" != "false" ]]; then
  printf 'The trusted-home-network setting is invalid.\n' >&2
  exit 2
fi

if [[ "${allow_unsupported}" == "true" ]]; then
  run_probe
  printf 'WARNING: unsupported-host override selected; this configuration is unqualified.\n' >&2
else
  if ! run_probe --require-supported-pi; then
    printf '%s\n' \
      'Preflight rejected this host.' \
      'Use 64-bit Raspberry Pi OS with at least 1 GB RAM and 8 GB free storage.' >&2
    exit 2
  fi
fi

if ! command -v docker >/dev/null 2>&1; then
  printf '%s\n' \
    'Docker Engine is missing. Install it using the official Raspberry Pi OS instructions:' \
    'https://docs.docker.com/engine/install/raspberry-pi-os/' >&2
  exit 1
fi
if ! docker compose version >/dev/null 2>&1; then
  printf '%s\n' \
    'The Docker Compose plugin is missing. Install it using the official instructions:' \
    'https://docs.docker.com/compose/install/linux/' >&2
  exit 1
fi
if ! docker info >/dev/null 2>&1; then
  printf 'Docker is installed but its daemon is unavailable. Start docker.service first.\n' >&2
  exit 1
fi
if ! command -v systemctl >/dev/null 2>&1; then
  printf 'systemd is required by this installation profile.\n' >&2
  exit 1
fi

docker_path="$(command -v docker)"
if [[ "${docker_path}" =~ [[:space:]] ]]; then
  printf 'Docker executable path contains unsupported whitespace.\n' >&2
  exit 1
fi

install -d -m 0700 -- "${CONFIG_DIR}"
umask 077
printf '%s\n' \
  "HOUSEHOLD_AGENT_BIND_ADDRESS=${bind_address}" \
  'HOUSEHOLD_AGENT_PORT=8787' \
  "HOUSEHOLD_AGENT_MODEL_PROVIDER=${model_provider}" \
  "HOUSEHOLD_AGENT_MODEL_NAME=${model_name}" \
  "HOUSEHOLD_AGENT_OLLAMA_URL=${ollama_url}" \
  "HOUSEHOLD_AGENT_ALLOW_LAN_MODELS=${allow_lan_models}" \
  "HOUSEHOLD_AGENT_TRUSTED_LAN_ROOT_ACCESS=${trusted_lan_root_access}" \
  'HOUSEHOLD_AGENT_HOME_GATEWAY=simulated' \
  'HOUSEHOLD_AGENT_DEMO_MODE=false' >"${ENV_FILE}"
chmod 0600 -- "${ENV_FILE}"

temporary_unit="$(mktemp)"
trap 'rm -f -- "${temporary_unit}"' EXIT
printf '%s\n' \
  '[Unit]' \
  'Description=Household Agent appliance container' \
  'Wants=network-online.target' \
  'After=docker.service network-online.target' \
  'Requires=docker.service' \
  '' \
  '[Service]' \
  'Type=oneshot' \
  'RemainAfterExit=yes' \
  "WorkingDirectory=${REPO_DIR}" \
  "ExecStart=${docker_path} compose --project-directory ${REPO_DIR} --env-file ${ENV_FILE} -f ${COMPOSE_FILE} up -d --build" \
  "ExecStop=${docker_path} compose --project-directory ${REPO_DIR} --env-file ${ENV_FILE} -f ${COMPOSE_FILE} down" \
  'TimeoutStartSec=900' \
  'TimeoutStopSec=120' \
  '' \
  '[Install]' \
  'WantedBy=multi-user.target' >"${temporary_unit}"
install -m 0644 -- "${temporary_unit}" "${UNIT_FILE}"

systemctl daemon-reload
systemctl enable household-agent-compose.service
systemctl restart household-agent-compose.service

healthy="false"
for _attempt in $(seq 1 30); do
  if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/health', timeout=2)" >/dev/null 2>&1; then
    healthy="true"
    break
  fi
  sleep 2
done
if [[ "${healthy}" != "true" ]]; then
  printf '%s\n' \
    'The service was installed but did not become healthy within 60 seconds.' \
    'Inspect it with: systemctl status household-agent-compose.service' \
    'And: docker compose -f deploy/raspberry-pi/compose.yaml logs' >&2
  exit 1
fi

printf '%s\n' \
  'Household Agent is healthy.' \
  'Persistent data is in the household-agent-data Docker volume.'
if [[ "${bind_address}" == "0.0.0.0" ]]; then
  printf '%s\n' \
    'LAN access is enabled at http://<pi-address>:8787/docs.' \
    'Do not forward this port from your router; TLS and consumer onboarding are not complete.'
else
  printf '%s\n' \
    'The service is loopback-only. From another computer use:' \
    'ssh -L 8787:127.0.0.1:8787 <user>@<pi-address>' \
    'Then open http://localhost:8787/docs.'
fi
