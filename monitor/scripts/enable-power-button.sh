#!/bin/bash
# Power button: GPIO12 (phys pin 32) ↔ GND
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Run with sudo: sudo bash $0" >&2
  exit 1
fi

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
USER_NAME="${SUDO_USER:-admin}"
HOME_DIR="$(getent passwd "$USER_NAME" | cut -d: -f6)"
APP_DIR="${HOME_DIR}/BabyBox/monitor"

apt-get install -y raspi-utils

# gpio-shutdown overlay can steal a GPIO — remove if present.
if [ -f /boot/firmware/config.txt ]; then
  BOOTCFG=/boot/firmware/config.txt
elif [ -f /boot/config.txt ]; then
  BOOTCFG=/boot/config.txt
else
  BOOTCFG=""
fi
if [ -n "$BOOTCFG" ] && grep -q '^dtoverlay=gpio-shutdown' "$BOOTCFG"; then
  sed -i '/^dtoverlay=gpio-shutdown/d' "$BOOTCFG"
  echo "Removed dtoverlay=gpio-shutdown from $BOOTCFG"
fi

sed "s|/home/admin/BabyBox/monitor|${APP_DIR}|g" \
  "${ROOT}/systemd/babybox-power.service" > /etc/systemd/system/babybox-power.service

systemctl daemon-reload
systemctl enable --now babybox-power.service
systemctl restart babybox-power.service

echo
echo "Installed babybox-power.service"
echo "Wiring: button → pin 32 (GPIO12), other side → GND (e.g. pin 30)"
echo "Hold ~0.8s → shutdown"
echo
echo "  sudo systemctl status babybox-power --no-pager"
echo "  sudo journalctl -u babybox-power -f"
echo "  pinctrl get 12   # hi=open, lo=pressed"
