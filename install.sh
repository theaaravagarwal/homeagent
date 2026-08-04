#!/usr/bin/env bash
# One-command Raspberry Pi OS Lite bootstrap for Household Agent.
set -euo pipefail

readonly REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
readonly PI_INSTALLER="${REPO_DIR}/scripts/install_pi.sh"
readonly COMPOSE_FILE="${REPO_DIR}/deploy/raspberry-pi/compose.yaml"
readonly ENV_FILE="/etc/household-agent/appliance.env"

original_args=("$@")
lan_enabled="false"

usage() {
  printf '%s\n' \
    'Usage: ./install.sh [--lan]' \
    '' \
    'Installs Docker when needed, starts Household Agent, and creates the root once.' \
    'The default is accessible only through an SSH tunnel.' \
    '  --lan   After root creation, expose port 8787 to the trusted LAN.' \
    '  --help  Show this help.'
}

while (($#)); do
  case "$1" in
    --lan) lan_enabled="true" ;;
    --help|-h) usage; exit 0 ;;
    *) printf 'Unknown option: %s\n' "$1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done

if [[ "${EUID}" -ne 0 ]]; then
  if ! command -v sudo >/dev/null 2>&1; then
    printf 'sudo is required; install it or run this script as root.\n' >&2
    exit 1
  fi
  exec sudo --preserve-env=HOMEAGENT_HOUSEHOLD_NAME,HOMEAGENT_ROOT_NAME,HOMEAGENT_ROOT_SLUG \
    -- "${REPO_DIR}/install.sh" "${original_args[@]}"
fi

if [[ ! -x "${PI_INSTALLER}" || ! -f "${REPO_DIR}/pyproject.toml" ]]; then
  printf 'Run ./install.sh from a complete Household Agent Git checkout.\n' >&2
  exit 1
fi

printf '%s\n' \
  'Household Agent Raspberry Pi bootstrap' \
  '  expected hostname: raspi' \
  '  default exposure: SSH tunnel only' \
  '  persistent data: named Docker volume'

current_hostname="$(hostname -s 2>/dev/null || true)"
if [[ "${current_hostname}" != "raspi" ]]; then
  printf 'NOTE: detected hostname %q; commands will use raspi.local only after you rename it.\n' \
    "${current_hostname:-unknown}" >&2
fi

"${PI_INSTALLER}" --check
if ! PYTHONPATH="${REPO_DIR}/src" python3 -m household_agent.hardware.probe \
  --require-supported-pi >/dev/null; then
  printf 'This host did not pass the supported Raspberry Pi preflight.\n' >&2
  exit 2
fi

install_docker() {
  if [[ ! -r /etc/os-release ]]; then
    printf 'Cannot identify Raspberry Pi OS.\n' >&2
    exit 1
  fi
  os_id="$(sed -n 's/^ID=//p' /etc/os-release | tr -d '"' | head -n 1)"
  codename="$(sed -n 's/^VERSION_CODENAME=//p' /etc/os-release | tr -d '"' | head -n 1)"
  architecture="$(dpkg --print-architecture)"
  case "${os_id}" in
    debian) docker_distribution="debian" ;;
    raspbian) docker_distribution="raspbian" ;;
    *) docker_distribution="" ;;
  esac
  if [[ -z "${docker_distribution}" || "${architecture}" != "arm64" || -z "${codename}" ]]; then
    printf '%s\n' \
      'Automatic Docker installation supports 64-bit Raspberry Pi OS based on Debian.' \
      "Detected: OS=${os_id:-unknown}, architecture=${architecture:-unknown}, codename=${codename:-unknown}" >&2
    exit 1
  fi

  conflicts="$(dpkg-query -W -f='${binary:Package}\n' \
    docker.io docker-compose docker-doc podman-docker containerd runc 2>/dev/null || true)"
  if [[ -n "${conflicts}" ]]; then
    printf '%s\n' \
      'Conflicting container packages are installed; refusing to remove them automatically:' \
      "${conflicts}" \
      'Review https://docs.docker.com/engine/install/raspberry-pi-os/ and remove conflicts explicitly.' >&2
    exit 1
  fi

  printf 'Installing Docker Engine from Docker\047s official %s repository...\n' \
    "${docker_distribution}"
  apt-get update
  apt-get install -y ca-certificates curl
  install -m 0755 -d /etc/apt/keyrings
  temporary_key="$(mktemp)"
  trap 'rm -f -- "${temporary_key}"' RETURN
  curl --fail --silent --show-error --location \
    "https://download.docker.com/linux/${docker_distribution}/gpg" --output "${temporary_key}"
  install -m 0644 "${temporary_key}" /etc/apt/keyrings/docker.asc
  printf 'deb [arch=%s signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/%s %s stable\n' \
    "${architecture}" "${docker_distribution}" "${codename}" \
    >/etc/apt/sources.list.d/docker.list
  apt-get update
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
  systemctl enable --now docker.service
}

if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
  install_docker
fi
if ! docker info >/dev/null 2>&1; then
  systemctl enable --now docker.service
fi

# Always bootstrap on loopback first so nobody on the LAN can race the unique-root ceremony.
"${PI_INSTALLER}" --install

household_name="${HOMEAGENT_HOUSEHOLD_NAME:-My Household}"
root_name="${HOMEAGENT_ROOT_NAME:-Household Root}"
root_slug="${HOMEAGENT_ROOT_SLUG:-owner}"

docker compose --project-directory "${REPO_DIR}" \
  --env-file "${ENV_FILE}" \
  -f "${COMPOSE_FILE}" \
  exec -T household-agent household-agent setup \
  --if-needed \
  --household-name "${household_name}" \
  --root-name "${root_name}" \
  --root-slug "${root_slug}"

if [[ "${lan_enabled}" == "true" ]]; then
  "${PI_INSTALLER}" --install --lan
fi

pi_user="${SUDO_USER:-<pi-user>}"
printf '\n%s\n' \
  'Installation complete.' \
  'From WSL, connect with:' \
  "  ssh -L 8787:127.0.0.1:8787 ${pi_user}@raspi.local" \
  'Then open this on Windows:' \
  '  http://localhost:8787/docs' \
  'Manage the service with:' \
  '  sudo systemctl status household-agent-compose.service'
if [[ "${lan_enabled}" == "true" ]]; then
  printf '%s\n' \
    'Trusted-LAN API access is also enabled at http://raspi.local:8787/docs.' \
    'Never port-forward 8787 from the public internet.'
fi
