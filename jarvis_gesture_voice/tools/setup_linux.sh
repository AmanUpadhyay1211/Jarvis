#!/usr/bin/env bash
# One-time privileged setup for Jarvis on Linux/Wayland.
#
# Under Wayland there is no XTEST, so input is injected through the kernel's
# uinput device instead. That node is root-only by default; this script grants
# the "input" group access to it and adds you to that group.
#
#   sudo ./tools/setup_linux.sh
#   # then log out and back in (group membership is applied at login)

set -euo pipefail

RULE_FILE=/etc/udev/rules.d/99-jarvis-uinput.rules
MODULE_FILE=/etc/modules-load.d/uinput.conf

if [[ $EUID -ne 0 ]]; then
    echo "This script must run as root:  sudo $0" >&2
    exit 1
fi

# The user who invoked sudo, not root.
TARGET_USER=${SUDO_USER:-}
if [[ -z $TARGET_USER || $TARGET_USER == root ]]; then
    echo "Could not determine the non-root user. Run via sudo from your own account." >&2
    exit 1
fi

echo "==> Ensuring the 'input' group exists"
getent group input >/dev/null || groupadd -r input

echo "==> Installing udev rule: $RULE_FILE"
cat >"$RULE_FILE" <<'EOF'
# Allow members of the "input" group to create virtual input devices.
# Required by jarvis_gesture_voice to move the cursor and press keys on Wayland.
KERNEL=="uinput", SUBSYSTEM=="misc", GROUP="input", MODE="0660", OPTIONS+="static_node=uinput"
EOF

echo "==> Loading the uinput module at boot: $MODULE_FILE"
echo uinput >"$MODULE_FILE"

echo "==> Loading uinput now (if not already loaded)"
modprobe uinput || true

echo "==> Adding '$TARGET_USER' to the 'input' group"
usermod -aG input "$TARGET_USER"

echo "==> Reloading udev rules"
udevadm control --reload-rules
udevadm trigger --subsystem-match=misc --sysname-match=uinput || true

echo
echo "Setup complete. Current permissions:"
ls -l /dev/uinput
echo
echo "IMPORTANT: log out and back in (or reboot) so your new group membership"
echo "takes effect, then verify with:"
echo
echo "    python -c 'import evdev; d = evdev.UInput(); print(\"uinput OK\"); d.close()'"
echo
