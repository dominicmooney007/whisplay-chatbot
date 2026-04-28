#!/usr/bin/env bash
# Whisplay voice chatbot launcher.
# Sources hailo-apps' setup_env.sh (kernel gate, .env vars, venv activation),
# adds the Whisplay driver to PYTHONPATH, and execs the chatbot in the venv's python.

set -euo pipefail

HAILO_APPS_DIR="/home/dom/hailo-apps-APC-Hailo10h-Hat+2-2026"
WHISPLAY_DRIVER_DIR="/home/dom/Whisplay/Driver"
PROJECT_DIR="/home/dom/whisplay-chatbot"

if [[ ! -d "${HAILO_APPS_DIR}" ]]; then
    echo "hailo-apps directory not found at ${HAILO_APPS_DIR}" >&2
    exit 1
fi
if [[ ! -d "${WHISPLAY_DRIVER_DIR}" ]]; then
    echo "Whisplay driver not found at ${WHISPLAY_DRIVER_DIR}" >&2
    exit 1
fi

# shellcheck disable=SC1091
source "${HAILO_APPS_DIR}/setup_env.sh"

export PYTHONPATH="${PROJECT_DIR}:${WHISPLAY_DRIVER_DIR}:${PYTHONPATH:-}"

exec python "${PROJECT_DIR}/chatbot.py" "$@"
