#!/usr/bin/env bash
# One-command Raspberry Pi OS Lite bootstrap for Household Agent.
set -euo pipefail

readonly REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
readonly PI_INSTALLER="${REPO_DIR}/scripts/install_pi.sh"
readonly WIZARD="${REPO_DIR}/scripts/installer_wizard.py"
readonly COMPOSE_FILE="${REPO_DIR}/deploy/raspberry-pi/compose.yaml"
readonly ENV_FILE="/etc/household-agent/appliance.env"
readonly HUE_LINKER="${REPO_DIR}/scripts/link_hue.py"

original_args=("$@")
lan_enabled="false"
non_interactive="false"
model_provider="${HOMEAGENT_MODEL_PROVIDER:-fake}"
model_name="${HOMEAGENT_MODEL_NAME:-qwen3:8b}"
ollama_url="${HOMEAGENT_OLLAMA_URL:-http://127.0.0.1:11434}"
allow_lan_models="${HOMEAGENT_ALLOW_LAN_MODELS:-false}"
trusted_lan_root_access="${HOMEAGENT_TRUSTED_LAN_ROOT_ACCESS:-false}"
household_name="${HOMEAGENT_HOUSEHOLD_NAME:-My Household}"
root_name="${HOMEAGENT_ROOT_NAME:-Owner}"
root_slug="${HOMEAGENT_ROOT_SLUG:-owner}"

run_hue_onboarding() {
  shift
  local bridge=""
  while (($#)); do
    case "$1" in
      --bridge)
        if [[ -z "${2:-}" || -n "${bridge}" ]]; then
          printf 'connect-hue accepts one --bridge http://PRIVATE-IP[:PORT] value.\n' >&2
          exit 2
        fi
        bridge="$2"
        shift 2
        ;;
      *)
        printf 'Unknown connect-hue option: %s\n' "$1" >&2
        exit 2
        ;;
    esac
  done
  if [[ "${EUID}" -ne 0 ]]; then
    if [[ -n "${bridge}" ]]; then
      exec sudo -- "${REPO_DIR}/install.sh" connect-hue --bridge "${bridge}"
    fi
    exec sudo -- "${REPO_DIR}/install.sh" connect-hue
  fi
  if [[ ! -f "${HUE_LINKER}" || ! -f "${ENV_FILE}" ]]; then
    printf 'Install Household Agent first with ./install.sh.\n' >&2
    exit 1
  fi
  if [[ -z "${bridge}" && ! -x "$(command -v avahi-browse || true)" ]]; then
    printf 'Installing the small local-network discovery helper...\n'
    apt-get update
    apt-get install -y avahi-utils
  fi
  local linker_args=(--env-file "${ENV_FILE}")
  if [[ -n "${bridge}" ]]; then
    linker_args+=(--bridge "${bridge}")
  fi
  python3 "${HUE_LINKER}" "${linker_args[@]}"
  systemctl restart household-agent-compose.service
  printf 'Hue connector is active. Open http://raspi.local:8787/docs and use the agent API.\n'
}

run_home_assistant_setup() {
  if [[ "${EUID}" -ne 0 ]]; then
    exec sudo -- "${REPO_DIR}/install.sh" setup-home-assistant
  fi
  if ! command -v docker >/dev/null 2>&1 || ! docker info >/dev/null 2>&1; then
    printf 'Docker is unavailable. Install Household Agent first with ./install.sh.\n' >&2
    exit 1
  fi
  if docker container inspect homeassistant >/dev/null 2>&1; then
    docker start homeassistant >/dev/null
    printf 'Home Assistant was already installed and has been started.\n'
  else
    printf '%s\n' \
      'Installing Home Assistant Container. This is a large first download and can take several minutes on a Pi 3.' \
      'Household Agent will continue running separately on port 8787.'
    docker run -d \
      --name homeassistant \
      --restart=unless-stopped \
      --privileged \
      --network=host \
      -e TZ="${TZ:-America/Los_Angeles}" \
      -v home-assistant-config:/config \
      ghcr.io/home-assistant/home-assistant:stable
  fi
  printf '%s\n' \
    'Home Assistant is starting at http://raspi.local:8123.' \
    'On this Wi-Fi, http://10.0.0.75:8123 also works.' \
    'Create its separate local administrator account in that page, then add Lutron Caséta.' \
    'This does not modify Apple Home or Household Agent pairings.'
}

run_browser_token() {
  if [[ "${EUID}" -ne 0 ]]; then
    exec sudo -- "${REPO_DIR}/install.sh" browser-token
  fi
  if [[ ! -f "${ENV_FILE}" ]]; then
    printf 'Install HomeAgent first with ./install.sh.\n' >&2
    exit 1
  fi
  docker compose --project-directory "${REPO_DIR}" \
    --env-file "${ENV_FILE}" \
    -f "${COMPOSE_FILE}" \
    exec -T household-agent homeagent access browser-token
}

run_trusted_home_network() {
  local enabled="true"
  if [[ "${1:-}" == "--disable" ]]; then
    enabled="false"
    shift
  fi
  if [[ "$#" -ne 0 ]]; then
    printf 'Usage: ./install.sh trust-home-network [--disable]\n' >&2
    exit 2
  fi
  if [[ "${EUID}" -ne 0 ]]; then
    if [[ "${enabled}" == "false" ]]; then
      exec sudo -- "${REPO_DIR}/install.sh" trust-home-network --disable
    fi
    exec sudo -- "${REPO_DIR}/install.sh" trust-home-network
  fi
  if [[ ! -f "${ENV_FILE}" ]]; then
    printf 'Install HomeAgent first with ./install.sh.\n' >&2
    exit 1
  fi
  if ! grep -qx 'HOUSEHOLD_AGENT_BIND_ADDRESS=0.0.0.0' "${ENV_FILE}"; then
    printf 'Trusted home-network access needs LAN app access. Re-run ./install.sh and choose private home Wi-Fi first.\n' >&2
    exit 1
  fi
  local temporary_env
  temporary_env="$(mktemp)"
  trap 'rm -f -- "${temporary_env}"' RETURN
  awk -v value="${enabled}" '\
    !/^HOUSEHOLD_AGENT_TRUSTED_LAN_ROOT_ACCESS=/ { print }\
    END { print "HOUSEHOLD_AGENT_TRUSTED_LAN_ROOT_ACCESS=" value }\
  ' "${ENV_FILE}" >"${temporary_env}"
  install -m 0600 -- "${temporary_env}" "${ENV_FILE}"
  systemctl restart household-agent-compose.service
  if [[ "${enabled}" == "true" ]]; then
    printf '%s\n' \
      'Trusted home-network access is on.' \
      'HomeAgent now opens without a browser token for private IP addresses on this LAN.' \
      'Turn it off later with: ./install.sh trust-home-network --disable'
  else
    printf 'Trusted home-network access is off; browser tokens are required again.\n'
  fi
}

if [[ "${1:-}" == "connect-hue" ]]; then
  run_hue_onboarding "$@"
  exit 0
fi
if [[ "${1:-}" == "setup-home-assistant" ]]; then
  if [[ "${#original_args[@]}" -ne 1 ]]; then
    printf 'setup-home-assistant does not accept additional options.\n' >&2
    exit 2
  fi
  run_home_assistant_setup
  exit 0
fi
if [[ "${1:-}" == "browser-token" ]]; then
  if [[ "${#original_args[@]}" -ne 1 ]]; then
    printf 'browser-token does not accept additional options.\n' >&2
    exit 2
  fi
  run_browser_token
  exit 0
fi
if [[ "${1:-}" == "trust-home-network" ]]; then
  shift
  run_trusted_home_network "$@"
  exit 0
fi
if [[ "${1:-}" == "discover-devices" ]]; then
  if [[ "${#original_args[@]}" -ne 1 ]]; then
    printf 'discover-devices does not accept additional options.\n' >&2
    exit 2
  fi
  exec python3 "${REPO_DIR}/scripts/discover_home_network.py"
fi

usage() {
  printf '%s\n' \
    'Usage: ./install.sh [--lan] [--non-interactive] | ./install.sh discover-devices | ./install.sh connect-hue | ./install.sh setup-home-assistant | ./install.sh browser-token | ./install.sh trust-home-network' \
    '' \
    'With no options, guides you through a short interactive setup.' \
    '  --lan              Preselect trusted home-network access.' \
    '  --non-interactive  Use safe defaults/environment values without questions.' \
    '  connect-hue        Find a local Philips Hue Bridge and pair after its button is pressed.' \
    '  setup-home-assistant Install the separate local Home Assistant Container for vendor integrations.' \
    '  browser-token       Print a short-lived HomeAgent browser-console token (requires local admin access).' \
    '  trust-home-network  Let private-LAN browsers use the root profile without a token.' \
    '  discover-devices   Safely list local HomeKit, Matter, Hue, and Lutron advertisements.' \
    '  --help             Show this help.'
}

while (($#)); do
  case "$1" in
    --lan) lan_enabled="true" ;;
    --non-interactive) non_interactive="true" ;;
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
  exec sudo --preserve-env=HOMEAGENT_HOUSEHOLD_NAME,HOMEAGENT_ROOT_NAME,HOMEAGENT_ROOT_SLUG,HOMEAGENT_MODEL_PROVIDER,HOMEAGENT_MODEL_NAME,HOMEAGENT_OLLAMA_URL,HOMEAGENT_ALLOW_LAN_MODELS,SSH_CONNECTION \
    -- "${REPO_DIR}/install.sh" "${original_args[@]}"
fi

if [[ ! -x "${PI_INSTALLER}" || ! -f "${WIZARD}" || ! -f "${REPO_DIR}/pyproject.toml" ]]; then
  printf 'Run ./install.sh from a complete Household Agent Git checkout.\n' >&2
  exit 1
fi

printf '%s\n' \
  'HomeAgent Raspberry Pi bootstrap' \
  '  expected hostname: raspi' \
  '  setup: guided when run without --non-interactive' \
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

if [[ "${non_interactive}" != "true" && -t 0 && -t 1 ]]; then
  wizard_output="$(mktemp)"
  trap 'rm -f -- "${wizard_output}"' EXIT
  suggested_ollama_url=""
  if [[ "${SSH_CONNECTION:-}" =~ ^([0-9.]+)[[:space:]] ]]; then
    suggested_ollama_url="http://${BASH_REMATCH[1]}:11434"
  fi
  wizard_arguments=(--output "${wizard_output}")
  if [[ -n "${suggested_ollama_url}" ]]; then
    wizard_arguments+=(--suggested-ollama-url "${suggested_ollama_url}")
  fi
  if [[ "${lan_enabled}" == "true" ]]; then
    wizard_arguments+=(--lan)
  fi
  python3 "${WIZARD}" "${wizard_arguments[@]}"
  mapfile -t wizard_values < <(python3 -c \
    'import json,sys; d=json.load(open(sys.argv[1], encoding="utf-8")); print(*[str(d[k]).lower() if isinstance(d[k], bool) else d[k] for k in ("lan_enabled","model_provider","model_name","ollama_url","allow_lan_models","household_name","root_name")], sep="\n")' \
    "${wizard_output}")
  if [[ "${#wizard_values[@]}" -ne 7 ]]; then
    printf 'The setup wizard returned invalid choices.\n' >&2
    exit 1
  fi
  lan_enabled="${wizard_values[0]}"
  model_provider="${wizard_values[1]}"
  model_name="${wizard_values[2]}"
  ollama_url="${wizard_values[3]}"
  allow_lan_models="${wizard_values[4]}"
  household_name="${wizard_values[5]}"
  root_name="${wizard_values[6]}"
elif [[ "${non_interactive}" != "true" ]]; then
  printf 'No interactive terminal detected; using safe defaults.\n'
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
HOMEAGENT_INSTALL_MODEL_PROVIDER="${model_provider}" \
HOMEAGENT_INSTALL_MODEL_NAME="${model_name}" \
HOMEAGENT_INSTALL_OLLAMA_URL="${ollama_url}" \
HOMEAGENT_INSTALL_ALLOW_LAN_MODELS="${allow_lan_models}" \
HOMEAGENT_INSTALL_TRUSTED_LAN_ROOT_ACCESS="false" \
  "${PI_INSTALLER}" --install

docker compose --project-directory "${REPO_DIR}" \
  --env-file "${ENV_FILE}" \
  -f "${COMPOSE_FILE}" \
  exec -T household-agent household-agent setup \
  --if-needed \
  --household-name "${household_name}" \
  --root-name "${root_name}" \
  --root-slug "${root_slug}"

if [[ "${lan_enabled}" == "true" ]]; then
  HOMEAGENT_INSTALL_MODEL_PROVIDER="${model_provider}" \
  HOMEAGENT_INSTALL_MODEL_NAME="${model_name}" \
  HOMEAGENT_INSTALL_OLLAMA_URL="${ollama_url}" \
  HOMEAGENT_INSTALL_ALLOW_LAN_MODELS="${allow_lan_models}" \
  HOMEAGENT_INSTALL_TRUSTED_LAN_ROOT_ACCESS="true" \
    "${PI_INSTALLER}" --install --lan
fi

pi_user="${SUDO_USER:-<pi-user>}"
printf '\n%s\n' \
  'HomeAgent installation complete.' \
  'From WSL, connect with:' \
  "  ssh -L 8787:127.0.0.1:8787 ${pi_user}@raspi.local" \
  'Then open this on Windows:' \
  '  http://localhost:8787/docs' \
  'Manage the service with:' \
  '  sudo systemctl status household-agent-compose.service'
if [[ "${lan_enabled}" == "true" ]]; then
  printf '%s\n' \
    'Trusted home-network access is enabled at http://raspi.local:8787/ (no browser token needed).' \
    'Never port-forward 8787 from the public internet.'
fi
