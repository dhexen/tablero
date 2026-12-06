#!/usr/bin/env bash
# Instala el agente del tablero como servicio de systemd del usuario.
# Ejecútalo desde una sesión gráfica (para que sepa abrir VS Code):  bash agente/install.sh
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
CFG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/tablero-agente"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
mkdir -p "$CFG_DIR" "$UNIT_DIR"

for t in git python3 claude; do
  command -v "$t" >/dev/null || { echo "Falta «$t» en el PATH. Instálalo y vuelve a ejecutar."; exit 1; }
done
command -v code >/dev/null || echo "Aviso: no encuentro «code» (VS Code); el agente trabajará igual pero sin abrirlo."
command -v gh >/dev/null || echo "Aviso: no encuentro «gh»; en vez de abrir el pull request dejará el enlace para abrirlo con un clic."

if [ ! -f "$CFG_DIR/config.json" ]; then
  cp "$DIR/config.ejemplo.json" "$CFG_DIR/config.json"
  echo "Configuración creada en $CFG_DIR/config.json"
fi

# Solo tu usuario puede leer la configuración (tema de ntfy) y los secretos (tokens).
chmod 700 "$CFG_DIR"
chmod 600 "$CFG_DIR/config.json"
[ -f "$CFG_DIR/secretos" ] && chmod 600 "$CFG_DIR/secretos"

# Entorno del servicio: el PATH de esta sesión (para encontrar claude, code, gh)
# y las variables de la sesión gráfica para que VS Code se abra en pantalla.
{
  echo "PATH=$PATH"
  echo "HOME=$HOME"
  echo "LANG=${LANG:-C.UTF-8}"
  echo "PYTHONUNBUFFERED=1"
  for v in DISPLAY WAYLAND_DISPLAY XAUTHORITY XDG_RUNTIME_DIR DBUS_SESSION_BUS_ADDRESS; do
    [ -n "${!v:-}" ] && echo "$v=${!v}"
  done
} > "$CFG_DIR/entorno"

cat > "$UNIT_DIR/tablero-agente.service" <<UNIT
[Unit]
Description=Agente del tablero (trabaja en las tareas que pasas a «en curso»)
After=network-online.target

[Service]
EnvironmentFile=$CFG_DIR/entorno
ExecStart=$(command -v python3) $DIR/agente.py
Restart=always
RestartSec=30

[Install]
WantedBy=default.target
UNIT

echo
echo "Comprobando configuración, repos y herramientas…"
python3 "$DIR/agente.py" --comprobar || { echo; echo "Arregla lo que falla y vuelve a ejecutar install.sh."; exit 1; }

systemctl --user daemon-reload
systemctl --user enable --now tablero-agente
# Que siga funcionando aunque cierres la sesión.
loginctl enable-linger "$USER" 2>/dev/null || echo "Aviso: no he podido activar «linger»; ejecuta: sudo loginctl enable-linger $USER"

echo
echo "Agente instalado y en marcha."
echo "  Ver qué hace:   journalctl --user -u tablero-agente -f"
echo "  Pararlo:        systemctl --user stop tablero-agente"
echo "  Configuración:  $CFG_DIR/config.json (tras cambiarla: systemctl --user restart tablero-agente)"
