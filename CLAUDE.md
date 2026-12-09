# tablero

## Tablero de tareas

El estado del proyecto vive en `.board/tasks.yaml`. Es la única fuente de verdad sobre qué está hecho, a medias, pendiente o por revisar.

- Al empezar una sesión, haz `git pull` y lee `.board/tasks.yaml` antes de proponer trabajo (puede haberse trabajado desde otro PC).
- Al empezar una tarea, ponla en `status: en_curso` y haz commit y push de ese cambio en ese momento, sin esperar al final, para que el tablero muestre en qué se está trabajando. Si no existe, créala con el siguiente `id` libre (`T-001`, `T-002`…).
- Cada tarea lleva `description` (qué se pidió, en 1-3 frases que entienda alguien que no conoce el proyecto) y `why` (por qué: el problema, la petición o la decisión que la motiva). Si cambia el alcance, actualízalos.
- Al terminar de implementar algo, ponlo en `status: revision`, no en `hecho`. Solo pasa a `hecho` cuando yo lo dé por revisado.
- Si una sesión acaba con algo a medias, déjalo en `en_curso` y escribe en `notes` qué falta exactamente y por dónde seguir.
- Si aparece trabajo nuevo que no se va a hacer ahora, añádelo como `pendiente`.
- En cada cambio actualiza el campo `updated` de la tarea y el de la cabecera con la fecha de hoy.
- Estados válidos: `pendiente`, `en_curso`, `revision`, `hecho`. Títulos cortos, una línea.
- Si una tarea tiene varios pasos o decisiones por tomar, desglósala en `subtasks` (cada una con `title`, `status` y, si hace falta, `notes`). Las decisiones abiertas se titulan «Decidir: …» y en `notes` van las opciones; al decidir, pasa la subtarea a `hecho` y anota lo elegido.
- Haz commit de `.board/tasks.yaml` junto con el código al que se refiere, y haz push: el tablero lee la rama por defecto en GitHub, no tu disco.

## Agente del PC Linux

- Al pasar una tarea a «En curso» desde el tablero se escribe `agent: cola`. El servicio de `agente/` (en el PC Linux 192.168.1.138, funciona con la tapa bajada y sin sesión iniciada) la recoge y trabaja en una rama `agente/<id>-…`.
- Claude trabaja como en una sesión de VS Code en ese proyecto (su CLAUDE.md, skills y hooks), con la petición casi tal cual y un envoltorio mínimo, sin fase de análisis. Si hay que decidir algo, deja preguntas y el agente las añade como subtareas «Decidir: …» con `options`, pone `agent: esperando` y avisa por ntfy. Las respuestas se dan desde la ficha del tablero (`answer` y `status: hecho` en cada decisión, `agent: cola`) y el agente retoma la misma sesión de Claude. Al acabar abre un pull request y deja la tarea en `revision`.
- «Pedir cambios al PC»: desde una tarea en `revision` con pull request, el tablero escribe `agent_request` (lo que hay que cambiar), `status: en_curso` y `agent: cola`. El agente sigue en la misma rama (`agent_branch`, o la sacada del enlace `pr`), con la misma sesión de Claude si está guardada; el pull request se actualiza solo (se comenta en vez de abrir otro) y al acabar borra `agent_request` y vuelve a `revision`.
- Si una tarea vuelve a «En curso» (el tablero olvida `agent_session` y `agent_branch`) pero su `pr` sigue abierto, el agente trabaja en la rama de ese pull request y le dice a Claude que parta de lo que ya hay; el pull request se actualiza en vez de abrir otro. Con «Reintentar donde se quedó» además conserva la conversación.
- Al pasar una tarea a «Hecho» desde el tablero, se fusiona su pull request (método merge, o squash/rebase si el repo solo admite esos) y se borra la rama `agente/…`. Si no se puede (conflictos, cerrado, borrador, el PC trabajando en ella), el tablero ofrece opciones en vez de mover la tarjeta. El token necesita «Pull requests: Read and write».
- Hace hasta `max_parallel` tareas a la vez (2), siempre de repos distintos. Mientras trabaja publica `estado.json` (fase, últimas acciones de Claude, última actividad) en la rama `uso` de este repo, junto a `uso.json`; el tablero lo enseña en la tarjeta y la ficha y avisa si lleva 10 min sin actividad. Además publica cada minuto `conversacion-<owner>-<repo>-<id>.json` con la conversación completa de Claude en la tarea (sus mensajes, acciones y errores, leídos del registro de la sesión en `~/.claude/projects`); la ficha la enseña con «Ver conversación». Las subtareas se marcan mientras trabaja: Claude escribe su estado en `.agente-progreso.json` (ignorado por git) y el agente lo sube al tablero cada minuto si cambia. «Parar la tarea» escribe `agent_stop: true`: el agente lo mira cada minuto, cierra Claude y deja la tarea en error con la sesión guardada para reintentar.
- Al acabar cada tarea, lo que Claude haya aprendido y sirva para las siguientes (`aprendizajes` en su JSON final; `obsoletas` para quitar) lo apunta el agente en la sección «Notas del agente» del CLAUDE.md de la rama base del repo, entre marcas, con commit directo (no va en el pull request). Esa sección no la edita Claude; el usuario puede borrar lo que no le sirva.
- Una tarea solo acaba si está terminada (todas las subtareas «hecho»), si tiene preguntas para el usuario o si da un error que no sabe resolver. Si Claude para antes (sin informe, con error o con subtareas pendientes), el agente retoma su sesión y le pide que siga, que busque cómo arreglar el error o que pregunte, hasta `max_continues` veces (3); después la deja en error con el motivo. Si Claude cierra varios turnos en una ejecución (p. ej. contesta a un aviso en cola al retomar), solo cuenta el último.
- Campos que usa: `agent` (`cola`, `trabajando`, `esperando`, `hecho`, `error`), `agent_session` y `agent_branch` (para retomar tras preguntar o al pedir cambios; se guardan al terminar si hay pull request), `agent_request` (cambios pedidos desde el tablero), `agent_cost` y `agent_tokens` (coste aproximado en USD y tokens acumulados de todas las ejecuciones de la tarea; el tablero los suma por proyecto), `agent_model` (modelo con el que trabajó: Opus por defecto, o el fijado a mano), `pr` (enlace al pull request) y `agent_notes` (informe de Claude). El campo `model` (`haiku`, `sonnet`, `opus`), si está, lo pone el usuario desde el tablero y fija el modelo a mano. No los borres a mano mientras `agent` sea `cola`, `trabajando` o `esperando`.
- Cambios en otro repo desde una tarea: Claude no tiene credenciales de GitHub, así que trabaja en la copia de ese repo (`../<dueño>__<repo>`, solo repos del agente) con un worktree y una rama con el mismo nombre que la de la tarea; al acabar, el agente la sube, abre allí su pull request, lo enlaza en el informe y lo apunta en `pr_otros` (enlaces separados por espacios). Al pasar la tarea a «Hecho», el tablero fusiona su pull request y también los de `pr_otros`. Al arrancar, el agente prueba un push `--dry-run` en cada repo y avisa por ntfy si el token no le deja escribir.
- Tareas que salen de otra (`related: T-x`, p. ej. las de «tareas_nuevas»): si T-x tiene un pull request abierto en el mismo repo, la rama de la nueva sale de la de T-x, así parte de sus cambios sin esperar a que se fusionen. Su pull request los lleva también; si se fusiona antes, el de T-x queda fusionado solo. Solo se abre pull request si la tarea tiene commits propios. Las subtareas «Ampliado en T-x: …» que el agente añade a la tarea de origen son solo apuntes: el tablero las marca «hecho» cuando T-x pasa a Hecho (se repasan en cada movimiento de tarjeta).
- Adjuntos: desde el tablero se pueden subir archivos (máx. 5 MB) al crear una tarea (muestras) o al «Pedir cambios al PC» (respuesta). Se guardan en `.board/adjuntos/<id>/` de la rama por defecto y la tarea los lista en `attachments` (cada uno con `name`, `path` y `from`: `peticion` o `respuesta`). El agente los copia a `.agente-adjuntos/<id>/` (ignorada por git) y le dice a Claude dónde están; no se borran al acabar.
- El agente edita `tasks.yaml` como texto, igual que el tablero: mantén cada tarea empezando por `- id:`, los campos con la sangría habitual y cada campo de una subtarea en una sola línea.
- El agente funciona en el mini PC, que se apaga solo cuando no tiene tareas. Al guardar un `tasks.yaml` con alguna tarea `agent: cola`, el tablero escribe la hora en `despertar.json` de la rama `despertar` de este repo (solo la hora: la rama es pública). Si la cola la escribe otra cosa (una sesión de Claude, un push a mano), hay que lanzar después `despertador-nas/despertar.py`, que escribe esa misma señal con git; la regla va en el bloque «Mandar una tarea al PC» que el agente mantiene en el CLAUDE.md de cada repo. El NAS la lee cada 3 min y enciende el mini PC por Wake-on-LAN (ver `despertador-nas/`). IPs fijas: mini PC 192.168.1.20, NAS 192.168.1.21.
- El agente se actualiza solo con `git pull` de este repo: un push que cambie `agente/` llega al PC en unos 10 minutos.

<!-- notas del agente: inicio (las mantiene el agente del tablero) -->
## Notas del agente

Lo aprendido en tareas anteriores de este repo (lo apunta el agente del tablero al acabar cada tarea; si algo está mal, bórralo sin más).

- index.html carga js-yaml desde CDN y no hay node_modules: para probar el JS solo se puede hacer `node --check` sobre el script extraído, y para el YAML usar python3 con yaml.
- Para probar index.html en un navegador sin red: copiarlo quitando los <link> de fuentes y el <script> de js-yaml del CDN, inyectar un openTask(...) con una tarea falsa y lanzar `timeout 40 google-chrome --headless=new --no-sandbox --user-data-dir=<dir nuevo> --screenshot=...`; con los enlaces extern
- Para ver qué hizo el agente en el PC: `journalctl --user -u tablero-agente --since "-2 days" | grep <repo>`; el agente no tiene tests, se prueba importando agente.py con importlib y sustituyendo `notify`, `git` y `read_board`.
- Las mejoras del agente (`agente.py`) no afectan a las tareas ya en marcha: el agente se reinicia solo cuando acaban todas, así que lo que se ve en el tablero de esas tareas depende de la versión antigua.
- `claude -p --resume <id>` con una sesión que no existe devuelve un result con `result` vacío, `errors: ["No conversation found…"]` y `startup_failure_reason: resume_target_not_found` (código de salida 0).
- En el mini PC no está pyflakes: `python3 -m venv /tmp/pf && /tmp/pf/bin/pip install -q pyflakes && /tmp/pf/bin/pyflakes agente/agente.py`. Para importar agente.py en pruebas hay que sustituir también `claude_env` (necesita cfg['workdir']).
- Para probar código del agente que trabaja con varias copias de repos: crear remotos bare en una ruta que contenga «github.com/<dueño>/<repo>.git» (p. ej. /tmp/x/r/github.com/dhexen/modelos.git), clonarlos en <workdir>/repos/<dueño>__<repo> y sustituir create_pr; así la detección por URL del remoto f
- Para probar código del agente que trabaja con varias copias de repos: crear remotos bare en una ruta que contenga «github.com/<dueño>/<repo>.git» (p. ej. /tmp/x/r/github.com/dhexen/modelos.git), clonarlos en <workdir>/repos/<dueño>__<repo> y sustituir create_pr, notify y commit_board (aplicando set_
- Para probar funciones JS de index.html que llaman a GitHub: copiar el trozo entre dos comentarios /* … */ a un .js con un gh() falso y ejecutarlo con node.
- /tmp se borra entre sesiones del agente: el venv de pyflakes en /tmp/pf hay que recrearlo cada vez.
- Para probar funciones de index.html que usan jsyaml (setTaskFields…): `npm install js-yaml@4` en una carpeta de /tmp, copiar a un .js los trozos de index.html que hacen falta (ALIASES, fold, normStatus, unquoteYaml, setTaskFields, la función a probar) con `const jsyaml=require('js-yaml')` y un today
- En el PC del agente no hay credenciales en las copias de los repos (`git fetch` falla con «could not read Username»): para leer el tablero de otro repo usar `git show origin/main:.board/tasks.yaml` en su copia (puede ir algo atrasada). python3 del sistema no trae yaml: `python3 -m venv /tmp/py && /t
- El mini PC se instaló de cero el 07/12/2026: las conversaciones de Claude y el journal anteriores están en el portátil (`ssh portatil`, agente parado allí), con las mismas rutas de repos que el mini PC.
- En el mini PC del agente no hay google-chrome: no se pueden hacer capturas de index.html; la lógica se prueba con node copiando el trozo de JS a un .js.
<!-- notas del agente: fin -->

<!-- modelos: inicio (lo mantiene el agente del tablero) -->
## Modelos: el más barato que haga bien cada cosa

- **Haiku**: buscar y leer código, resúmenes, cambios mecánicos (textos, renombrar, formato, configuración), actualizar `.board/tasks.yaml`.
- **Sonnet** (por defecto): casi todo lo demás: funciones nuevas, bugs acotados, tests, documentación.
- **Opus**: solo cuando hace falta razonar mucho: diseño o arquitectura, bugs difíciles, refactors grandes, seguridad.
- Subagentes: pasa `model: "haiku"` para explorar o buscar, `"sonnet"` para trabajo delegado normal; no lances subagentes para lo que se resuelve con pocas llamadas.
- En una sesión interactiva no puedes cambiar tu propio modelo: si para la tarea pedida el de la sesión es claramente excesivo (Opus para algo trivial) o se queda corto, dilo en una línea al empezar (se cambia con `/model`).
- El agente del PC Linux trabaja como una sesión de VS Code, con Opus por defecto (delegando en subagentes más baratos como aquí); un campo `model` en la tarea, puesto desde el tablero, fija otro.

## Mandar una tarea al PC sin el tablero web

- Poner una tarea en `en_curso` sin el campo `agent` significa que la haces tú en esta sesión: el PC no la toca.
- Para que la haga el agente del PC: `status: en_curso` y `agent: cola` en `.board/tasks.yaml`, commit y push a la rama por defecto. Después despierta al mini PC (se apaga cuando no tiene trabajo y solo el tablero web avisa solo): `python3 <clon local de dhexen/tablero>/despertador-nas/despertar.py` (en Windows, `python`). Si no hay clon a mano, haz `git clone --depth 1 https://github.com/dhexen/tablero.git` en una carpeta temporal y lánzalo desde ahí. Si falla, dilo: la tarea esperará hasta que el mini PC se encienda por otro motivo.
<!-- modelos: fin -->
