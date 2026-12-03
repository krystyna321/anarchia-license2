#!/bin/bash
# Serwer licencji i bot w jednym serwisie.
# Bot restartuje się sam (co 30 s), a jego awaria nigdy nie wyłącza serwera licencji.
(
  while true; do
    if [ -n "$DISCORD_TOKEN" ]; then
      python bot/bot.py
      echo "Bot się zatrzymał – restart za 30 s"
    else
      echo "Brak DISCORD_TOKEN – bot nie startuje (ustaw go w Render -> Environment)"
    fi
    sleep 30
  done
) &
exec node server.js
