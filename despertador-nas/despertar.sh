#!/bin/sh
# Despierta el mini PC del agente (Wake-on-LAN) cuando el tablero pone tareas en cola.
# Corre en el NAS (Alt-F, busybox) cada 3 min desde cron; lo instala arranque.sh al encender el NAS.
#
# El tablero, al dejar tareas en cola para el PC, escribe la hora en despertar.json de la rama «despertar» del repo
# del tablero (público). Aquí solo se lee ese archivo, sin credenciales: si la hora es más nueva que la última vista,
# se manda el paquete mágico. Si el mini PC ya está encendido lo ignora, así que no hace falta comprobarlo.
. /tmp/despertar.conf          # MAC, SENAL (URL de la API), DNS, RECIENTE
VISTO=/tmp/despertar.visto     # última hora de la señal ya atendida
LOG=/tmp/despertar.log
log() { echo "$(date '+%F %T') $*" >> $LOG; tail -n 200 $LOG > $LOG.t && mv $LOG.t $LOG; }

# El router anuncia primero un DNS que no responde; pon el del router delante (udhcpc lo reescribe al renovar).
if [ -n "$DNS" ] && ! head -3 /etc/resolv.conf | grep -q "^nameserver $DNS\$"; then
  sed -i "1i nameserver $DNS" /etc/resolv.conf
fi

ts=$(curl -sf -m30 -H "Accept: application/vnd.github.raw" -H "User-Agent: tablero-nas" "$SENAL" \
     | tr -d ' \r\n' | sed -n 's/.*"ts":\([0-9]*\).*/\1/p')
if [ -z "$ts" ]; then log "ERROR: no he podido leer la señal del tablero"; exit 1; fi

if [ -f $VISTO ]; then
  nuevo=$([ "$ts" -gt "$(cat $VISTO)" ] && echo 1)
else
  # Recién encendido el NAS: solo cuenta si la señal es reciente (tareas puestas en cola mientras estaba apagado).
  nuevo=$([ $(( $(date +%s) - ts )) -lt "${RECIENTE:-1800}" ] && echo 1)
fi
echo "$ts" > $VISTO
echo "$(date '+%F %T') señal $ts" > /tmp/despertar.ultimo

if [ -n "$nuevo" ]; then
  if ether-wake -b -i eth0 "$MAC"; then log "tareas en cola (señal $ts): WoL enviado a $MAC"
  else log "ERROR: no he podido enviar el WoL"; fi
fi
