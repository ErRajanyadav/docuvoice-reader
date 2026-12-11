#!/usr/bin/env bash
# ============================================================================
# DocuVoice Reader — one-command setup (Linux/macOS)
#
# Usage:
#   bash install.sh
#
# Installs every system-level dependency (Tesseract OCR + Hindi language
# pack, Poppler for PDF rendering, Tk for the GUI)
# and every Python package this project needs, in one go.
# ============================================================================
set -e

echo "=============================================="
echo " DocuVoice Reader — Setup"
echo "=============================================="

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

PYTHON_BIN="python3"
if ! command -v python3 >/dev/null 2>&1; then
    PYTHON_BIN="python"
fi

if [[ "$OSTYPE" == "linux-gnu"* ]]; then
    echo "--> Detected Linux. Installing system packages via apt-get..."
    if command -v sudo >/dev/null 2>&1; then
        SUDO="sudo"
    else
        SUDO=""   # already root (common in containers), or sudo genuinely isn't available
    fi
    export DEBIAN_FRONTEND=noninteractive
    # Don't let a failing THIRD-PARTY repo (PPAs, Docker's repo, VS Code's
    # repo, etc. are common causes) abort the whole install — the packages
    # we need come from the main Ubuntu/Debian repos, which usually still
    # succeed even when `apt-get update` reports errors for unrelated ones.
    $SUDO apt-get update || echo "(Some repositories failed to update — continuing anyway.)"
    $SUDO apt-get install -y \
        python3-tk \
        python3-pip \
        tesseract-ocr \
        tesseract-ocr-hin \
        poppler-utils

elif [[ "$OSTYPE" == "darwin"* ]]; then
    echo "--> Detected macOS. Installing system packages via Homebrew..."
    if ! command -v brew >/dev/null 2>&1; then
        echo "Homebrew not found. Install it first: https://brew.sh"
        exit 1
    fi
    brew install tesseract tesseract-lang poppler

else
    echo "--> Unrecognized OS ($OSTYPE). Skipping system package install."
    echo "    Make sure Tesseract OCR (+ Hindi data), Poppler, and Tk are installed manually."
fi

echo "--> Installing Python packages..."
install_python_deps() {
    "$PYTHON_BIN" -m pip install --upgrade pip setuptools wheel "$@" && \
    "$PYTHON_BIN" -m pip install -r requirements.txt --only-binary=:all: "$@"
}

if install_python_deps; then
    :
elif install_python_deps --break-system-packages; then
    echo "(Used --break-system-packages: this system's Python is 'externally managed' —"
    echo " common on newer Ubuntu/Debian. Safe for a personal app like this one.)"
else
    echo "--> Pre-built wheels weren't available for one or more packages; retrying without that restriction..."
    "$PYTHON_BIN" -m pip install -r requirements.txt --break-system-packages
fi

echo "=============================================="
echo " Setup complete! Run the app with:"
echo "   $PYTHON_BIN main.py"
echo "=============================================="
