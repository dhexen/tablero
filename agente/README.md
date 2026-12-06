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

## Modelos

Para no gastar tokens de más, cada fase usa el modelo justo:

- **Análisis**: siempre con `models.plan` (Sonnet por defecto). Además del plan, propone con qué modelo implementar: Haiku para cambios pequeños y mecánicos, Sonnet para la mayoría y Opus solo para lo difícil.
- **Implementación**: con el modelo propuesto, que queda anotado en la tarea (`agent_model`) y se ve en la tarjeta. Si en la ficha del tablero eliges un modelo a mano (campo `model`), ese manda. Si el propuesto no está en `models.allowed`, usa `models.default`.
- Se le pide que use subagentes con Haiku para buscar y explorar.
- El informe de la tarea dice qué modelo se usó y cuánto costó.
- Al arrancar, el agente deja una pauta de modelos en el `CLAUDE.md` de la rama por defecto de cada repo, entre marcas `<!-- modelos: … -->`, para que también la sigan las sesiones que abres a mano. Si cambia la pauta en `agente.py`, se actualiza sola; lo que hay fuera de las marcas no lo toca. Para desactivarlo: `"model_guide": false`.

## Seguridad

Qué puede ver y hacer cada pieza, y cómo está limitado:

- **El tablero** (`index.html`, en GitHub Pages) es una web estática pública, pero no contiene datos: sin token solo enseña datos de ejemplo. Los datos salen de `.board/tasks.yaml` de cada repo con **tu** token de GitHub, que se guarda solo en el navegador (`localStorage`) y solo se envía a `api.github.com`. Una contraseña en la página no protegería nada (se salta mirando el código); la protección real es el token y la privacidad de los repos. Mantén el token solo en tus dispositivos y con caducidad.
- **Repos públicos**: cualquiera puede *leer* `.board/tasks.yaml` de un repo público, pero no escribir: solo quien tenga permiso de escritura puede cambiar la rama principal, y el agente solo lee la rama principal de cada repo (los pull requests o forks de otros no le llegan). Por eso: deja público solo `dhexen/tablero` (la página lo necesita) y pon privados `kanji-srs`, `test` y `washitsu`: `gh repo edit dhexen/kanji-srs --visibility private --accept-visibility-change-consequences` (y lo mismo con los otros dos). No añadas colaboradores a los repos: quien pueda escribir en la rama principal puede poner una tarea en cola y el PC la ejecutará.
- **ntfy**: el tema no está en el repo, solo en `~/.config/tablero-agente/config.json` del PC. Pero en ntfy.sh quien conozca el nombre del tema lee los avisos, así que usa uno largo y aleatorio (`openssl rand -hex 12`); `--comprobar` avisa si es fácil de adivinar. Si usas un tema protegido, pon el token de acceso en `secretos` como `NTFY_TOKEN=tk_…` (o `ntfy_token` en la configuración).
- **El token de GitHub del PC** (`GH_TOKEN` en `secretos`) es lo más delicado: si alguien entra en el PC, puede hacer con él lo que permita. Usa un token «fine-grained» (GitHub → Settings → Developer settings) limitado **solo a los repos de la lista** y con **Contents: Read and write** + **Pull requests: Read and write** + Metadata: Read. Sin Administration, no puede borrar repos ni cambiar ajustes; sin scope `repo` clásico, no toca los demás repos. Ponle caducidad y renuévalo. Ahora mismo es un token clásico con `repo`, `workflow`, `read:org` y `gist`: cámbialo.
- **Claude** trabaja sin pedir permisos (`--dangerously-skip-permissions`), por eso se le recorta el entorno: se lanza **sin `GH_TOKEN` ni `NTFY_TOKEN`** (el push y el pull request los hace el agente) y con `claude_deny` (órdenes bloqueadas: `git push`, `git remote/config/credential`, `gh`, `sudo`, `ssh`, `rm -rf` sobre `/` o `~`, lectura de `secretos`, `config.json`, `~/.ssh` y `~/.config/gh`). Es una barrera razonable, no un aislamiento total: para eso, ejecuta el servicio con un usuario de Linux propio sin acceso a tus otros archivos.
- **Ramas principales**: `python3 ~/tablero/agente/proteger.py` revisa visibilidad, colaboradores y si la rama principal permite force-push o borrado; con `--aplicar` los prohíbe (los pushes normales siguen valiendo, el agente sigue actualizando `tasks.yaml`). Ejecútalo con tu sesión de `gh` o con `PROTEGER_TOKEN=<token con administración>`, nunca con el token del agente. En repos privados con cuenta gratuita GitHub no ofrece protección de ramas; ahí vale el token limitado.

## Día a día

- Ver qué hace: `journalctl --user -u tablero-agente -f`
- Comprobar la configuración: `python3 ~/tablero/agente/agente.py --comprobar`
- Configuración: `~/.config/tablero-agente/config.json` (repos, ramas base, tiempo máximo, aviso por ntfy, modelos). Tras cambiarla: `systemctl --user restart tablero-agente`.
- Probar el aviso al móvil: `python3 ~/tablero/agente/agente.py --probar-aviso` (necesita `ntfy_topic` en la configuración y la app ntfy suscrita a ese tema).
- Se actualiza solo: cada 10 minutos hace `git pull` de este repo y se reinicia si hay versión nueva.
