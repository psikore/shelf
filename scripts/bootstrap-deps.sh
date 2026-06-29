#!/usr/bin/env bash
# Provide the native C/C++ dependencies (libuv, mbedTLS) for the Linux / WSL build.
#
# Unlike the Windows build (which uses prebuilt libs under shelf/third_party/, see
# bootstrap-deps.ps1), ppmux's CMake build on Linux consumes libuv + mbedTLS from
# the SYSTEM via pkg-config / find_library. So the dependency story here is simply
# the distro package manager. mbedTLS 2.x (Ubuntu's libmbedtls-dev) and 3.x both
# work — version differences are handled in tls.hpp / ws.hpp.
set -euo pipefail

if command -v apt-get >/dev/null 2>&1; then
  echo "Installing build toolchain + libuv + mbedTLS via apt..."
  sudo apt-get update -qq
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y \
    build-essential cmake pkg-config libuv1-dev libmbedtls-dev
elif command -v dnf >/dev/null 2>&1; then
  sudo dnf install -y gcc-c++ cmake pkgconf-pkg-config libuv-devel mbedtls-devel
elif command -v pacman >/dev/null 2>&1; then
  sudo pacman -S --needed --noconfirm base-devel cmake pkgconf libuv mbedtls
else
  echo "Unsupported distro: install libuv + mbedTLS development packages (and cmake," \
       "a C++ toolchain, pkg-config) with your package manager, then build with CMake." >&2
  exit 1
fi

echo
echo "Done. Build ppmux:"
echo "  cmake -S ppmux -B ppmux/build && cmake --build ppmux/build"
