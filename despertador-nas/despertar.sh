#!/bin/sh
# Despierta el mini PC del agente (Wake-on-LAN) cuando el tablero pone tareas en cola.
# Corre en el NAS (Alt-F, busybox) cada 3 min desde cron; lo instala arranque.sh al encender el NAS.
#
# El tablero, al dejar tareas en cola para el PC, escribe la hora en despertar.json de la rama «despertar» del repo
# del tablero (público). Aquí solo se lee ese archivo, sin credenciales: si la hora es más nueva que la última vista,
# se manda el paquete mágico. Si el mini PC ya está encendido lo ignora, así que no hace falta comprobarlo.
#
# Después de cada WoL se comprueba (ping) que el mini PC responde. Si no responde se repite el WoL en cada vuelta y,
# pasados AVISO_MIN minutos, se avisa al móvil por ntfy: lo normal es que esté colgado (09/12/2026 se quedó colgado
# al apagarse, con el LED encendido, y las tareas esperaron dos horas sin que nadie se enterase).
. /tmp/despertar.conf          # MAC, SENAL (URL de la API), DNS, RECIENTE, IP, AVISO_MIN, INSISTIR_MIN
[ -f /tmp/despertar.ntfy ] && . /tmp/despertar.ntfy   # NTFY_TOPIC (y NTFY_SERVER): fuera del repo, que es público
VISTO=/tmp/despertar.visto     # última hora de la señal ya atendida
PEND=/tmp/despertar.pendiente  # «<hora del primer WoL> <avisado 0|1>» mientras el mini PC no responda
LOG=/tmp/despertar.log
log() { echo "$(date '+%F %T') $*" >> $LOG; tail -n 200 $LOG > $LOG.t && mv $LOG.t $LOG; }

avisar() {   # $1 título, $2 texto, $3 prioridad (1-5)
  [ -n "$NTFY_TOPIC" ] || { log "sin NTFY_TOPIC: no aviso ($1)"; return; }
  if curl -sf -m30 -H "Title: $1" -H "Priority: ${3:-3}" -H "Tags: computer" -d "$2" \
       "${NTFY_SERVER:-https://ntfy.sh}/$NTFY_TOPIC" > /dev/null; then log "aviso ntfy: $1"
  else log "ERROR: no he podido avisar por ntfy ($1)"; fi
}

despertar() { ether-wake -b -i eth0 "$MAC"; }

# El router anuncia primero un DNS que no responde; pon el del router delante (udhcpc lo reescribe al renovar).
if [ -n "$DNS" ] && ! head -3 /etc/resolv.conf | grep -q "^nameserver $DNS\$"; then
  sed -i "1i nameserver $DNS" /etc/resolv.conf
fi

# ¿Se despertó el mini PC tras el último WoL? (va antes de leer la señal: no depende de GitHub)
if [ -n "$IP" ] && [ -f $PEND ]; then
  read inicio avisado < $PEND
  min=$(( ($(date +%s) - inicio) / 60 ))
  if ping -c1 -W3 "$IP" > /dev/null 2>&1; then
    rm -f $PEND
    log "el mini PC responde ($min min tras el WoL)"
    [ "$avisado" = 1 ] && avisar "El mini PC ya responde" "Ha vuelto $min min después de avisarlo. Recogerá las tareas en cola." 3
  elif [ "$min" -ge "${INSISTIR_MIN:-60}" ]; then
    rm -f $PEND
    log "el mini PC sigue sin responder tras $min min: dejo de insistir hasta la próxima señal"
  else
    despertar && log "el mini PC no responde ($min min): repito el WoL"
    if [ "$avisado" != 1 ] && [ "$min" -ge "${AVISO_MIN:-12}" ]; then
      echo "$inicio 1" > $PEND
      avisar "El mini PC no se enciende" "Hay tareas en cola y el mini PC no responde $min min después del Wake-on-LAN. Si tiene el LED encendido, está colgado: mantén el botón 5 s hasta que se apague y vuelve a pulsarlo. Si está apagado, púlsalo una vez." 4
    fi
  fi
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
  if despertar; then
    log "tareas en cola (señal $ts): WoL enviado a $MAC"
    # Se comprueba en la próxima vuelta (3 min): de sobra para arrancar (tarda ~30 s).
    [ -f $PEND ] || echo "$(date +%s) 0" > $PEND
  else log "ERROR: no he podido enviar el WoL"; fi
fi
