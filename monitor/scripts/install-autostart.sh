#!/bin/bash
# Install BabyBox boot AP + web autostart on the Raspberry Pi.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
USER_NAME="${SUDO_USER:-admin}"
HOME_DIR="$(getent passwd "$USER_NAME" | cut -d: -f6)"
APP_DIR="${HOME_DIR}/BabyBox/monitor"

if [ "$(id -u)" -ne 0 ]; then
  echo "Run with sudo: sudo bash $0" >&2
  exit 1
fi

if [ ! -d "$APP_DIR" ]; then
  echo "Expected app at $APP_DIR" >&2
  exit 1
fi

if [ ! -f "${APP_DIR}/app/main.py" ]; then
  echo "Expected ${APP_DIR}/app/main.py" >&2
  exit 1
fi

if [ ! -x "${APP_DIR}/.venv/bin/python" ]; then
  echo "Missing venv at ${APP_DIR}/.venv — create it first" >&2
  echo "  python3 -m venv --system-site-packages ${APP_DIR}/.venv" >&2
  echo "  ${APP_DIR}/.venv/bin/pip install -r ${APP_DIR}/requirements.txt" >&2
  exit 1
fi

apt-get update
apt-get install -y hostapd dnsmasq python3-picamera2 libgpiod2 ffmpeg fonts-dejavu-core alsa-utils pulseaudio-utils

# Flask + DHT-11 / OLED libraries inside the app venv
"${APP_DIR}/.venv/bin/pip" install -r "${APP_DIR}/requirements.txt"

# CSI camera / GPIO access for the web service user
usermod -aG video,gpio,i2c,audio "$USER_NAME" 2>/dev/null || true

# Photos / clips gallery + sensor history folders
SAVE_DIR="$(getent passwd "$USER_NAME" | cut -d: -f6)/Save_BabyBox"
install -d -o "$USER_NAME" -g "$USER_NAME" -m 755 "$SAVE_DIR"
install -d -o "$USER_NAME" -g "$USER_NAME" -m 755 "$SAVE_DIR/camera"
install -d -o "$USER_NAME" -g "$USER_NAME" -m 755 "$SAVE_DIR/sensors"
install -d -o "$USER_NAME" -g "$USER_NAME" -m 755 "$SAVE_DIR/nightlight"
install -d -o "$USER_NAME" -g "$USER_NAME" -m 755 "$SAVE_DIR/notifications"
install -d -o "$USER_NAME" -g "$USER_NAME" -m 755 "$SAVE_DIR/alarm_clock"

install -m 755 "${ROOT}/scripts/babybox-boot-wifi" /usr/local/sbin/babybox-boot-wifi
install -m 755 "${ROOT}/scripts/babybox-wifi" /usr/local/sbin/babybox-wifi

install -m 644 "${ROOT}/systemd/babybox-boot-wifi.service" /etc/systemd/system/babybox-boot-wifi.service
sed "s|/home/admin/BabyBox/monitor|${APP_DIR}|g; s|User=admin|User=${USER_NAME}|g; s|Group=admin|Group=${USER_NAME}|g" \
  "${ROOT}/systemd/babybox-web.service" > /etc/systemd/system/babybox-web.service
sed "s|/home/admin/BabyBox/monitor|${APP_DIR}|g; s|User=admin|User=${USER_NAME}|g; s|Group=admin|Group=${USER_NAME}|g" \
  "${ROOT}/systemd/babybox-dht.service" > /etc/systemd/system/babybox-dht.service
sed "s|/home/admin/BabyBox/monitor|${APP_DIR}|g; s|User=admin|User=${USER_NAME}|g; s|Group=admin|Group=${USER_NAME}|g" \
  "${ROOT}/systemd/babybox-mq135.service" > /etc/systemd/system/babybox-mq135.service
sed "s|/home/admin/BabyBox/monitor|${APP_DIR}|g; s|User=admin|User=${USER_NAME}|g; s|Group=admin|Group=${USER_NAME}|g" \
  "${ROOT}/systemd/babybox-oled.service" > /etc/systemd/system/babybox-oled.service

# hostapd / dnsmasq only started by boot script or restore_ap — not always-on
systemctl disable --now hostapd 2>/dev/null || true
systemctl disable --now dnsmasq 2>/dev/null || true
systemctl unmask hostapd 2>/dev/null || true

if [ ! -f /etc/hostapd/hostapd.conf ]; then
  cat > /etc/hostapd/hostapd.conf <<'EOF'
interface=wlan0
driver=nl80211
ssid=BABY_BOX_SETUP
hw_mode=g
channel=7
ieee80211n=1
wmm_enabled=1
macaddr_acl=0
auth_algs=1
ignore_broadcast_ssid=0
wpa=2
wpa_passphrase=Sas23766732
wpa_key_mgmt=WPA-PSK
rsn_pairwise=CCMP
country_code=RU
EOF
else
  sed -i 's/^ssid=.*/ssid=BABY_BOX_SETUP/' /etc/hostapd/hostapd.conf
  sed -i 's/^wpa_passphrase=.*/wpa_passphrase=Sas23766732/' /etc/hostapd/hostapd.conf
fi
echo 'DAEMON_CONF="/etc/hostapd/hostapd.conf"' > /etc/default/hostapd

if [ ! -f /etc/dnsmasq.d/babybox-ap.conf ]; then
  cat > /etc/dnsmasq.d/babybox-ap.conf <<'EOF'
interface=wlan0
bind-interfaces
dhcp-range=192.168.4.2,192.168.4.20,255.255.255.0,24h
domain=local
address=/#/192.168.4.1
EOF
fi

# Prefer drop-in over replacing whole dnsmasq.conf if missing essentials
if [ ! -f /etc/dnsmasq.conf ]; then
  echo 'conf-dir=/etc/dnsmasq.d/,*.conf' > /etc/dnsmasq.conf
fi

cat > /etc/sudoers.d/babybox-wifi <<EOF
${USER_NAME} ALL=(root) NOPASSWD: /usr/local/sbin/babybox-wifi
EOF
chmod 440 /etc/sudoers.d/babybox-wifi

cat > /etc/sudoers.d/babybox-shutdown <<EOF
${USER_NAME} ALL=(root) NOPASSWD: /sbin/shutdown
EOF
chmod 440 /etc/sudoers.d/babybox-shutdown

systemctl daemon-reload
systemctl enable babybox-boot-wifi.service
systemctl enable babybox-web.service
systemctl enable babybox-dht.service
systemctl enable babybox-mq135.service
systemctl enable babybox-oled.service

echo
echo "Installed. Reboot to test:"
echo "  sudo reboot"
echo
echo "Flow:"
echo "  1) Boot → always AP BABY_BOX_SETUP / Sas23766732 + website"
echo "  2) Phone → http://192.168.4.1:5000/wifi → enter home Wi-Fi"
echo "  3) Pi joins home Wi-Fi → site on that network IP:5000"
echo "  4) Camera page auto-loads MJPEG from http://<pi-ip>:5000/stream"
echo "  5) Photos/videos save to ${SAVE_DIR}/camera and show in Записи"
echo
echo "Camera notes:"
echo "  - venv must see system picamera2: python3 -m venv --system-site-packages ${APP_DIR}/.venv"
echo "  - user ${USER_NAME} is in groups video,gpio (re-login/reboot after first install)"
echo "  - quick check: rpicam-hello -t 2000"
echo "  - video clips need ffmpeg (installed by this script)"
echo
# Kernel DHT driver (more reliable than userspace bitbang on Pi)
if [ -f /boot/firmware/config.txt ]; then
  BOOTCFG=/boot/firmware/config.txt
elif [ -f /boot/config.txt ]; then
  BOOTCFG=/boot/config.txt
else
  BOOTCFG=""
fi
if [ -n "$BOOTCFG" ]; then
  if grep -q 'dtoverlay=dht11' "$BOOTCFG"; then
    sed -i 's/^dtoverlay=dht11.*/dtoverlay=dht11,gpiopin=4/' "$BOOTCFG"
  else
    echo 'dtoverlay=dht11,gpiopin=4' >> "$BOOTCFG"
  fi
  echo "DHT overlay set to dtoverlay=dht11,gpiopin=4 in $BOOTCFG (reboot if pin changed)"

  # Power button userspace service (pinctrl). Remove kernel overlay if present.
  if grep -q '^dtoverlay=gpio-shutdown' "$BOOTCFG"; then
    sed -i '/^dtoverlay=gpio-shutdown/d' "$BOOTCFG"
    echo "Removed dtoverlay=gpio-shutdown (using babybox-power.service)"
  fi
fi

apt-get install -y raspi-utils
sed "s|/home/admin/BabyBox/monitor|${APP_DIR}|g" \
  "${ROOT}/systemd/babybox-power.service" > /etc/systemd/system/babybox-power.service
systemctl enable babybox-power.service

echo "DHT-11 notes:"
echo "  - VCC→3.3V (pin 1), GND→pin 6, DATA→pin 7 (BCM GPIO 4)"
echo "  - kernel overlay: dtoverlay=dht11,gpiopin=4"
echo "  - separate service: sudo systemctl status babybox-dht"
echo "  - check file: cat /tmp/babybox-dht.json"
echo "  - sensor history: ${SAVE_DIR}/sensors/"
echo "  - check API: curl -s http://127.0.0.1:5000/api/status"
echo
echo "MQ-135 notes:"
echo "  - VCC→5V (pin 2), GND→pin 6, DOUT→pin 11 (BCM GPIO 17)"
echo "  - DOUT is digital threshold (pot on board); mapped to 450/1500 ppm for UI"
echo "  - separate service: sudo systemctl status babybox-mq135"
echo "  - check file: cat /tmp/babybox-mq135.json"
echo "  - if inverted: Environment=MQ135_ALARM_IS_LOW=0"
echo
echo "Power button notes:"
echo "  - Button: GPIO3 (phys pin 5) ↔ GND (phys pin 20)"
echo "  - service: sudo systemctl status babybox-power"
echo "  - Hold ~0.8s → shutdown; press while halted → power on"
echo
echo "OLED SSD1306 notes:"
echo "  - GND→pin 9, VDD→3.3V pin 17, SDA→pin 15 (BCM22), SCK→pin 16 (BCM23)"
echo "  - soft I2C (hardware I2C1 pins 3/5 stay free for power button)"
echo "  - service: sudo systemctl status babybox-oled"
echo "  - shows large HH:MM fullscreen on boot"
