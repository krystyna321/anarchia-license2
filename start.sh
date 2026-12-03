#!/bin/bash
# Serwer licencji i bot startują razem. Gdy któryś padnie, kontener się kończy,
# a Render uruchamia go od nowa.
node server.js &
python bot/bot.py &
wait -n
exit 1
