#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail

echo "=== NoBorders Android Termux Agent Setup ==="
pkg update -y
pkg install -y python libjpeg-turbo zlib openssl termux-api
termux-setup-storage || true

python3 -m pip install --upgrade pip
python3 -m pip install aiohttp cryptography pillow

echo ""
echo "Setup complete! Copy the 'noborders' folder or install this package, then run:"
echo "  python3 -m noborders.phone.agent --name \"My Android\" --pin <6_DIGIT_PIN> [--mac-url http://<MAC_IP>:8765] [--relay https://<RELAY_URL> --mac-id <MAC_ID>]"
