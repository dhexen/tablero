# Agente del tablero

Servicio para un PC Linux que trabaja solo en las tareas que pasas a «En curso» desde el tablero.

1. El tablero escribe `agent: cola` en la tarea.
2. El agente (cada minuto) la ve, la marca `agent: trabajando`, crea la rama `agente/<id>-<título>`, abre VS Code y lanza Claude Code sin supervisión.
3. Al acabar sube la rama, abre un pull request y pasa la tarea a `status: revision` con `agent: hecho` (o `error`), `pr` y `agent_notes` (el informe de Claude).

Nunca la pasa a `hecho`: eso lo decides tú tras revisar el pull request.

## Instalar

En el PC Linux, desde una sesión gráfica:

```bash
git clone https://github.com/dhexen/tablero.git ~/tablero
bash ~/tablero/agente/install.sh
```

Requisitos: `git` con permiso de push a tus repos, `python3`, `claude` con sesión iniciada; `code` y `gh` (con `gh auth login`) son opcionales pero recomendables.

Para que Claude trabaje sin supervisión necesita un token de larga duración: ejecuta `claude setup-token` y guarda la línea `CLAUDE_CODE_OAUTH_TOKEN=…` en `~/.config/tablero-agente/secretos`.

## Día a día

- Ver qué hace: `journalctl --user -u tablero-agente -f`
- Comprobar la configuración: `python3 ~/tablero/agente/agente.py --comprobar`
- Configuración: `~/.config/tablero-agente/config.json` (repos, ramas base, tiempo máximo, aviso por ntfy). Tras cambiarla: `systemctl --user restart tablero-agente`.
- Probar el aviso al móvil: `python3 ~/tablero/agente/agente.py --probar-aviso` (necesita `ntfy_topic` en la configuración y la app ntfy suscrita a ese tema).
- Se actualiza solo: cada 10 minutos hace `git pull` de este repo y se reinicia si hay versión nueva.
