#!/bin/sh
# Script de usuario de Alt-F (USER_SCRIPT en /etc/misc.conf): al encender el NAS copia el despertador a /tmp (RAM,
# para que cron no despierte los discos cada pocos minutos) y lo programa en cron.
DIR=$(cd "$(dirname "$0")" && pwd)
case "$1" in
  start)
    cp "$DIR/despertar.sh" "$DIR/despertar.conf" /tmp/
    # Claves SSH autorizadas para root: Alt-F no guarda /root en la flash, así que se reponen en cada arranque.
    if [ -f "$DIR/authorized_keys" ]; then
      mkdir -p /root/.ssh && chmod 700 /root/.ssh
      cp "$DIR/authorized_keys" /root/.ssh/authorized_keys && chmod 600 /root/.ssh/authorized_keys
    fi
    (crontab -l 2>/dev/null | grep -v despertar.sh; echo "*/3 * * * * /bin/sh /tmp/despertar.sh #tablero") | crontab - ;;
  stop)
    crontab -l 2>/dev/null | grep -v despertar.sh | crontab - ;;
  status)
    crontab -l | grep despertar.sh; tail -5 /tmp/despertar.log 2>/dev/null; cat /tmp/despertar.ultimo 2>/dev/null ;;
esac
