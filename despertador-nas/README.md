# Despertador del mini PC en el NAS

El mini PC del agente se apaga solo cuando no tiene tareas (lo hace su kit, en `dhexen/test`, carpeta `minipc/`).
Para volver a encenderlo cuando hay trabajo, sin depender del portátil:

1. El tablero (`index.html`, `signalWake`), al guardar un `tasks.yaml` con alguna tarea `agent: cola`, escribe la hora
   en `despertar.json` de la rama `despertar` de este repo. Es una rama aparte porque el agente reescribe `uso`
   entera. Solo lleva la hora (`ts`, segundos desde 1970): la rama es pública y hay repos privados.
   Si la cola la escribe otra cosa (una sesión de Claude, un `git push` a mano), `python3 despertador-nas/despertar.py`
   escribe la misma señal con git y tus credenciales (sin token aparte). El agente pone esa regla en el CLAUDE.md de
   cada repo, en el bloque que mantiene entre marcas `<!-- modelos: … -->`.
2. El NAS (D-Link DNS-320L con [Alt-F](https://sourceforge.net/projects/alt-f/) 1.0) lee ese archivo cada 3 min con
   la API de GitHub, sin token, y si la hora es más nueva que la última vista manda el paquete Wake-on-LAN
   (`ether-wake`). Si el mini PC ya está encendido, lo ignora.
3. Después de cada WoL comprueba con ping (`IP`) que el mini PC responde. Si no, repite el WoL en cada vuelta, a los
   `AVISO_MIN` (12) min avisa al móvil por ntfy («El mini PC no se enciende»: si tiene el LED encendido está colgado,
   botón 5 s y volver a pulsar) y a los `INSISTIR_MIN` (60) deja de insistir hasta la próxima señal. Cuando vuelve a
   responder lo dice también. Estado en `/tmp/despertar.pendiente`. Es por el 09/12/2026: el mini PC se colgó al
   apagarse y las tareas esperaron dos horas sin que nadie se enterase (en el mini PC hay además un watchdog que lo
   reinicia si pasa otra vez: `minipc/README.md` de `dhexen/test`).

## IPs fijas

El router (usuario de la operadora) no deja reservar IPs, así que cada equipo tiene su IP fija configurada en él mismo,
fuera del rango que reparte el DHCP del router (192.168.1.128-253), con el router como DNS:

- Mini PC: **192.168.1.20** (netplan, `/etc/netplan/00-installer-config.yaml`; la versión DHCP está en
  `/root/00-installer-config.yaml.dhcp`). El WoL va por MAC, no depende de la IP.
- NAS: **192.168.1.21** (Alt-F, `/etc/network/interfaces`, guardado en la flash).

## Instalación en el NAS

- Archivos en `/mnt/sda2/tablero-despertar/` (disco del NAS): `despertar.sh`, `despertar.conf`, `arranque.sh` y
  `despertar.ntfy` (`NTFY_TOPIC=…`, el mismo tema que el agente; solo en el NAS porque este repo es público).
- `/etc/misc.conf` tiene `USER_SCRIPT="/mnt/sda2/tablero-despertar/arranque.sh"` (guardado en la flash con
  `/usr/sbin/loadsave_settings -sf`). Al arrancar copia los scripts a `/tmp` (para no despertar los discos) y añade la
  línea de cron.
- Ver cómo va: `ssh root@<NAS>` y `/mnt/sda2/tablero-despertar/arranque.sh status` (registro en `/tmp/despertar.log`,
  última lectura en `/tmp/despertar.ultimo`).
- La contraseña de root/web de Alt-F está en el portátil, en `~/.config/minipc/nas-clave` (copias en el PC Windows,
  `credenciales-casa/`, y en el NAS, `/mnt/sda2/credenciales-casa/`).
- SSH con clave: `arranque.sh` repone `/root/.ssh/authorized_keys` desde `authorized_keys` del mismo directorio (Alt-F
  no guarda `/root`). Su SSH (dropbear de 2017) solo firma con ssh-rsa: `-o PubkeyAcceptedAlgorithms=+ssh-rsa`.
- El router anuncia como primer DNS una IP que no responde; el script pone el router (`DNS` en `despertar.conf`)
  delante en `/etc/resolv.conf`.

Para actualizar: copia los archivos de esta carpeta a `/mnt/sda2/tablero-despertar/` (sin `\r`) y ejecuta
`arranque.sh start`.
