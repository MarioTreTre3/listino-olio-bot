#!/usr/bin/env bash
# Installa il bot del listino olio su un server Ubuntu/Debian sempre acceso.
# Uso:  [TELEGRAM_TOKEN=...] curl -fsSL https://raw.githubusercontent.com/MarioTreTre3/listino-olio-bot/main/server/install.sh | sudo bash
set -euo pipefail

REPO="https://github.com/MarioTreTre3/listino-olio-bot.git"
APP=/opt/olio-bot
DATA=/var/lib/olio-bot
ENV=/etc/olio-bot.env

echo "==> Installo i pacchetti necessari"
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq git python3 python3-venv >/dev/null

echo "==> Scarico il bot"
if [ -d "$APP/.git" ]; then git -C "$APP" pull -q; else git clone -q "$REPO" "$APP"; fi
python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install -q --upgrade pip
"$APP/.venv/bin/pip" install -q -r "$APP/requirements.txt"

id olio-bot >/dev/null 2>&1 || useradd --system --home "$DATA" --shell /usr/sbin/nologin olio-bot
mkdir -p "$DATA"
# porta con sé lo storico già raccolto, se c'è
[ -f "$DATA/state.json" ] || { [ -f "$APP/state.json" ] && cp "$APP/state.json" "$DATA/state.json"; } || true
chown -R olio-bot:olio-bot "$DATA"

if [ -n "${TELEGRAM_TOKEN:-}" ]; then
  printf 'TELEGRAM_TOKEN=%s\n' "$TELEGRAM_TOKEN" > "$ENV"
  chmod 600 "$ENV"
elif [ ! -s "$ENV" ]; then
  echo
  read -r -s -p "Incolla il token del bot Telegram (non si vedrà) e premi Invio: " TOKEN < /dev/tty
  echo
  printf 'TELEGRAM_TOKEN=%s\n' "$TOKEN" > "$ENV"
  chmod 600 "$ENV"
fi

cat > /etc/systemd/system/olio-bot.service <<UNIT
[Unit]
Description=Bot Telegram listino olio Borsa Merci Bari
After=network-online.target
Wants=network-online.target

[Service]
User=olio-bot
EnvironmentFile=$ENV
Environment=STATE_FILE=$DATA/state.json
Environment=PYTHONUNBUFFERED=1
ExecStart=$APP/.venv/bin/python $APP/olio_bot.py --daemon
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --now olio-bot >/dev/null
systemctl restart olio-bot
sleep 4
echo
systemctl --no-pager --lines=5 status olio-bot | sed -n '1,3p;/olio_bot/,$p' | tail -6
echo
echo "==> Fatto! Il bot è acceso. Comandi utili:"
echo "    sudo journalctl -u olio-bot -f      # vedere cosa fa"
echo "    sudo systemctl restart olio-bot     # riavviarlo"
echo "    curl -fsSL https://raw.githubusercontent.com/MarioTreTre3/listino-olio-bot/main/server/install.sh | sudo bash   # aggiornarlo"
