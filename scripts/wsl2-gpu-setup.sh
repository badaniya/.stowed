#!/usr/bin/env bash
# WSL2 GPU setup for OpenGL apps (Ghostty 1.2+ in particular).
#
# WSLg exposes the GPU through D3D12, but Mesa on Ubuntu 24.04 does not
# auto-select the d3d12 Gallium driver. OpenGL then falls back to llvmpipe and
# renders on the CPU. CUDA/nvidia-smi still see the GPU in that state, which
# makes the problem look like a Ghostty regression.
#
# This installs the wrapper that WSLg's Windows Start Menu shortcut can use and
# sets the driver for login/systemd sessions. Safe to rerun; system files are
# backed up before changes. The stowed `wsl` package supplies the desktop entry,
# environment.d file and Ghostty override.
#
# Usage: wsl2-gpu-setup.sh [--check]
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
mode=apply
case "${1:-}" in
  --check) mode=check ;;
  "") ;;
  *) printf 'usage: wsl2-gpu-setup.sh [--check]\n' >&2; exit 2 ;;
esac

wrapper=/usr/local/bin/ghostty
marker='managed by .stowed wsl2-gpu-setup'

need_wsl() {
  if [[ ! -d /mnt/c/Windows ]]; then
    printf 'Not a WSL2 host: /mnt/c/Windows is missing.\n' >&2
    exit 1
  fi
}

report() {
  if ! command -v glxinfo >/dev/null 2>&1; then
    printf 'glxinfo not installed; install mesa-utils to verify.\n'
    return 1
  fi
  local out
  # Probe the driver the wrapper uses. Bare glxinfo is expected to report
  # llvmpipe because Mesa does not select d3d12 on its own.
  out="$(GALLIUM_DRIVER=d3d12 glxinfo -B 2>/dev/null | grep -E 'Device:|Accelerated:' || true)"
  printf 'D3D12 probe:\n%s\n' "${out:-glxinfo produced no device information}"
  if grep -q 'Accelerated: yes' <<<"$out"; then
    printf 'OK: hardware OpenGL is reachable; the wrapper passes it to Ghostty.\n'
    return 0
  fi
  printf 'WARN: D3D12 is not reachable. Check the Windows NVIDIA driver and wsl --update.\n' >&2
  return 1
}

need_wsl

if [[ $mode == check ]]; then
  if report; then exit 0; else exit 1; fi
fi

# 1) Wrapper used by WSLg Start Menu launches. TryExec/Exec are reduced to a
#    binary path, so `env VAR=...` in the desktop entry is discarded.
if [[ -x /usr/bin/ghostty ]]; then
  if [[ -f $wrapper ]] && grep -q "$marker" "$wrapper"; then
    printf 'Wrapper already installed: %s\n' "$wrapper"
  elif [[ -e $wrapper ]]; then
    backup="$wrapper.bak-$(date +%Y%m%d-%H%M%S)"
    sudo cp -a "$wrapper" "$backup"
    printf 'Backed up existing wrapper: %s\n' "$backup"
    install_wrapper=1
  else
    install_wrapper=1
  fi
  if [[ ${install_wrapper:-0} == 1 ]]; then
    sudo tee "$wrapper" >/dev/null <<'WRAPPER'
#!/bin/sh
# managed by .stowed wsl2-gpu-setup
# WSLg: Mesa on Ubuntu 24.04 does not auto-select the D3D12 Gallium driver, so
# Ghostty 1.2+ falls back to llvmpipe and burns every CPU core. WSLg's Windows
# Start Menu shortcuts call this path directly and drop `env` prefixes from
# Exec=, so the driver must be set here.
# Only force D3D12 when WSLg exposes the GPU device; on GPU-less WSL Mesa must
# keep its default (software) driver or Ghostty cannot create a context.
if [ -e /dev/dxg ]; then
  : "${GALLIUM_DRIVER:=d3d12}"
  export GALLIUM_DRIVER
fi
exec /usr/bin/ghostty "$@"
WRAPPER
    sudo chmod 0755 "$wrapper"
    printf 'Installed wrapper: %s\n' "$wrapper"
  fi
else
  printf 'Skipping wrapper: /usr/bin/ghostty is not installed.\n' >&2
fi

# 2) Login sessions read /etc/environment through PAM.
if [[ ! -e /dev/dxg ]]; then
  printf 'Skipping GALLIUM_DRIVER: /dev/dxg is missing (no WSLg GPU).\n' >&2
elif ! grep -q '^GALLIUM_DRIVER=' /etc/environment 2>/dev/null; then
  sudo cp -a /etc/environment "/etc/environment.bak-$(date +%Y%m%d-%H%M%S)" 2>/dev/null || true
  printf '\n# WSLg: force Mesa D3D12 Gallium driver for OpenGL apps\nGALLIUM_DRIVER=d3d12\n' \
    | sudo tee -a /etc/environment >/dev/null
  printf 'Added GALLIUM_DRIVER to /etc/environment\n'
else
  printf '/etc/environment already sets GALLIUM_DRIVER\n'
fi

# 3) Current systemd user session. environment.d covers future sessions.
if command -v systemctl >/dev/null 2>&1; then
  systemctl --user set-environment GALLIUM_DRIVER=d3d12 2>/dev/null || true
fi

# 4) Make the stowed desktop override visible to launchers.
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true
fi

if [[ ! -L $HOME/.config_wsl ]]; then
  printf 'WARN: ~/.config_wsl is not a stow symlink; run: stow -d %q wsl\n' "$repo_root" >&2
fi

report || true
printf '\nNext: close all Ghostty windows and reopen from the Start Menu.\n'
printf 'If the shortcut still calls /usr/bin/ghostty, restart WSL so WSLg\n'
printf 'regenerates it, or repoint it (see README: WSL2 Environment Setup).\n'
