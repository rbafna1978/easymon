#!/usr/bin/env bash
# install.sh — installs easymon from GitHub into ~/.local/bin/easymon

set -euo pipefail

GITHUB_USER="rbafna1978"
REPO="easymon"
BRANCH="main"
TARGET_DIR="${HOME}/.local/bin"
TARGET_FILE="${TARGET_DIR}/easymon"
SOURCE_URL="https://raw.githubusercontent.com/${GITHUB_USER}/${REPO}/${BRANCH}/easymon.py"

printf "\nInstalling easymon to %s\n\n" "${TARGET_FILE}"

if ! command -v python3 >/dev/null 2>&1; then
  echo "Python 3 is required. Install Python 3 and rerun this script."
  exit 1
fi

mkdir -p "${TARGET_DIR}"

if command -v curl >/dev/null 2>&1; then
  curl -fsSL "${SOURCE_URL}" -o "${TARGET_FILE}"
elif command -v wget >/dev/null 2>&1; then
  wget -qO "${TARGET_FILE}" "${SOURCE_URL}"
else
  echo "curl or wget is required to download easymon.py"
  exit 1
fi

chmod +x "${TARGET_FILE}"

if ! python3 -c "import psutil" >/dev/null 2>&1; then
  echo "psutil not found. Installing for current user..."
  python3 -m pip install --user "psutil>=5.9.0"
fi

echo
if [[ ":$PATH:" != *":${TARGET_DIR}:"* ]]; then
  echo "${TARGET_DIR} is not in your PATH."
  echo "Add this line to your shell profile (~/.zshrc or ~/.bashrc):"
  echo "  export PATH=\"${TARGET_DIR}:\$PATH\""
  echo "Then restart your shell or run:"
  echo "  export PATH=\"${TARGET_DIR}:\$PATH\""
else
  echo "${TARGET_DIR} is already in your PATH."
fi

echo
echo "Installed. Run: easymon"
