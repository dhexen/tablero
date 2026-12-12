# tablero

## Tablero de tareas

El estado del proyecto vive en `.board/tasks.yaml`. Es la única fuente de verdad sobre qué está hecho, a medias, pendiente o por revisar.

- Al empezar una sesión, haz `git pull` (puede haberse trabajado desde otro PC). No leas `.board/tasks.yaml` entero, que pesa mucho: saca la lista con `grep -nE '^ *- id:|^ {2,4}(title|status):' .board/tasks.yaml` y abre solo el bloque de la tarea que toque. Las tareas hechas hace días están en `.board/hecho.yaml`: búscalas ahí con grep si hacen falta, y cuéntalas al elegir el siguiente `id` libre.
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

- **El tablero y el agente solo enseñan y lanzan tareas.** No reintentan, no crean tareas ni escriben en los CLAUDE.md. Cómo se hace y se comprueba cada tarea lo deciden las instrucciones de su proyecto; quien revisa es el usuario. La única revisión automática es la que él marca en una tarea (`review: true`): al acabar un turno con cambios, `models.review` (Sonnet) los mira en una conversación nueva y lo apunta en el informe, sin arreglar nada.
- `agent: cola` en una tarea es «lánzala en el PC». El servicio de `agente/` (mini PC) la recoge y abre una conversación de Claude en ese proyecto, con la petición y una nota mínima (`AWAY`, `WORK` y `PLAN` en `agente.py`):
  - con la tarea en `pendiente`, Claude solo **prepara el plan** (modo plan, no puede cambiar nada). Queda en `agent_notes`, con `agent: plan`, y la tarea sigue en pendiente. El tablero lo pide al crear la tarea (casilla «Preparar el plan ahora») o con «Preparar el plan»;
  - con la tarea en `en_curso`, Claude trabaja en la rama `agente/<id>-…`. Cuando para, acabada o con una pregunta, el agente sube la rama, abre el pull request (si hay commits) y la pasa a `revision`.
- Todo es la misma conversación (`agent_session`). Lo que el usuario contesta en la ficha va en `agent_request` y le llega tal cual; pasar una tarea con plan a «En curso» equivale a «adelante». Si falla, queda `agent: error` y se puede reintentar desde la ficha.
- Las preguntas de Claude van en su mensaje; ya no se crean subtareas «Decidir» ni existe `agent: esperando`.
- Una tarea solo llega a «Hecho» desde el tablero si su cambio queda fusionado. El tablero mira antes en GitHub cómo está la tarea (la página puede llevar rato abierta), fusiona su pull request (y los de `pr_otros`, y si hay rama sin pull request lo abre) y borra la rama `agente/…`. Si hay conflictos, la manda al PC con `agent_merge: true`: el agente intenta fusionar; si no puede, Claude pone la rama al día, y al fusionarse pasa sola a `hecho` (si no, queda en `revision`). La única excepción es un pull request cerrado a propósito, y se pregunta. El token necesita «Pull requests: Read and write».
- Harness rsc: los proyectos que lo llevan fijan su versión en `.rsc.json` (`catalogVersion`). Antes de lanzar a Claude, el agente instala en su copia la versión que fija la rama por defecto (`ensure_harness`). El tablero avisa si hay una más nueva: «Instalar» crea una tarea para el PC y «Descartar» escribe `harness_descartada` en la cabecera del tasks.yaml. Si Claude trabaja en un worktree (`.worktrees/`), el agente junta lo que haya hecho en la rama de la tarea.
- Hace hasta `max_parallel` tareas a la vez (2), siempre de repos distintos; las que están en curso van antes que los planes. Mientras trabaja publica `estado.json` y `conversacion-<owner>-<repo>-<id>.json` en la rama `uso` de este repo: es lo que se ve en directo en la ficha. `estado.json` lleva también la versión del programa (se publica al menos cada 5 min): de ahí sale «Mini PC encendido · al día». «Parar la tarea» escribe `agent_stop: true`.
- Archivo de hechas: cuando no hay tareas en marcha, el agente pasa una vez al día a `.board/hecho.yaml` (rama por defecto) las tareas en `hecho` que llevan 3 días sin tocarse (`archive_days`; 0 lo desactiva). El tablero las sigue enseñando en «Hecho», solo para consultar, y las cuenta en costes y al numerar tareas nuevas.
- Campos que usa: `agent` (`cola`, `trabajando`, `plan`, `hecho`, `error`), `agent_session` y `agent_branch` (conversación y rama de la tarea), `agent_request` (lo que se ha contestado), `agent_merge` (fusionarla y cerrarla), `agent_stop`, `agent_cost` y `agent_tokens` (gasto acumulado), `agent_model`, `pr`, `pr_otros` y `agent_notes` (la conversación, resumida). Los campos `model` (fija el modelo) y `review` (revisión al acabar), si están, los pone el usuario. No los toques a mano mientras `agent` sea `cola` o `trabajando`.
- Cambios en otro repo desde una tarea: Claude no tiene credenciales de GitHub, así que trabaja en la copia de ese repo (`../<dueño>__<repo>`, solo repos del agente) con un worktree y una rama con el mismo nombre que la de la tarea; al acabar, el agente la sube, abre allí su pull request, lo enlaza en el informe y lo apunta en `pr_otros` (enlaces separados por espacios). Al pasar la tarea a «Hecho», el tablero fusiona su pull request y también los de `pr_otros`. Al arrancar, el agente prueba un push `--dry-run` en cada repo y avisa por ntfy si el token no le deja escribir.
- Si una tarea lleva `related: T-x` y T-x tiene un pull request abierto en el mismo repo, su rama sale de la de T-x.
- Adjuntos: desde el tablero se pueden subir archivos (máx. 5 MB) al crear una tarea (muestras) o al contestar en la ficha (respuesta). Se guardan en `.board/adjuntos/<id>/` de la rama por defecto y la tarea los lista en `attachments` (cada uno con `name`, `path` y `from`: `peticion` o `respuesta`). El agente los copia a `.agente-adjuntos/<id>/` (ignorada por git) y le dice a Claude dónde están; no se borran al acabar.
- El agente edita `tasks.yaml` como texto, igual que el tablero: mantén cada tarea empezando por `- id:`, los campos con la sangría habitual y cada campo de una subtarea en una sola línea.
- El agente funciona en el mini PC, que se apaga solo cuando no tiene tareas. Al guardar un `tasks.yaml` con alguna tarea `agent: cola`, el tablero escribe la hora en `despertar.json` de la rama `despertar` de este repo (solo la hora: la rama es pública). Si la cola la escribe otra cosa (una sesión de Claude, un push a mano), hay que lanzar después `despertador-nas/despertar.py`, que escribe esa misma señal con git; la regla está en el bloque «Mandar una tarea al PC» del CLAUDE.md de cada repo. El NAS la lee cada 3 min y enciende el mini PC por Wake-on-LAN (ver `despertador-nas/`). IPs fijas: mini PC 192.168.1.20, NAS 192.168.1.21.
- Pruebas (también en cada pull request, `.github/workflows/comprobar.yml`): `python3 -m unittest discover -s tests -p "test_*.py"` (el agente, con un Claude simulado) y `cd tests && npm ci && npm test` (el tablero en Chrome con un GitHub simulado; `CHROME_PATH` si no está en /usr/bin/google-chrome).
- El agente se actualiza solo con `git pull` de este repo: un push que cambie `agente/` llega al PC en unos 10 minutos.

## Notas del agente

Lo aprendido en tareas anteriores de este repo.

- index.html carga js-yaml desde CDN y no hay node_modules: para probar el JS solo se puede hacer `node --check` sobre el script extraído, y para el YAML usar python3 con yaml.
- Para probar index.html en un navegador sin red: copiarlo quitando los <link> de fuentes y el <script> de js-yaml del CDN, inyectar un openTask(...) con una tarea falsa y lanzar `timeout 40 google-chrome --headless=new --no-sandbox --user-data-dir=<dir nuevo> --screenshot=...`; con los enlaces extern
- Para ver qué hizo el agente en el PC: `journalctl --user -u tablero-agente --since "-2 days" | grep <repo>`.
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
- En el mini PC del agente hay Google Chrome en /usr/bin/google-chrome (desde el 9 dic 2026): se pueden hacer capturas de index.html con --headless=new.

## Modelos: el más barato que haga bien cada cosa

- **Haiku**: buscar y leer código, resúmenes, cambios mecánicos (textos, renombrar, formato, configuración), actualizar `.board/tasks.yaml`.
- **Sonnet** (por defecto): casi todo lo demás: funciones nuevas, bugs acotados, tests, documentación.
- **Opus**: solo cuando hace falta razonar mucho: diseño o arquitectura, bugs difíciles, refactors grandes, seguridad.
- Subagentes: pasa `model: "haiku"` para explorar o buscar, `"sonnet"` para trabajo delegado normal; no lances subagentes para lo que se resuelve con pocas llamadas.
- En una sesión interactiva no puedes cambiar tu propio modelo: si para la tarea pedida el de la sesión es claramente excesivo (Opus para algo trivial) o se queda corto, dilo en una línea al empezar (se cambia con `/model`).
- El PC usa el `model` del `.claude/settings.json` del proyecto (si no tiene, `opusplan`: Opus prepara el plan y Sonnet lo hace); un campo `model` en la tarea fija otro.

## Mandar una tarea al PC sin el tablero web

- Poner una tarea en `en_curso` sin el campo `agent` significa que la haces tú en esta sesión: el PC no la toca.
- Para que la haga el agente del PC: `status: en_curso` y `agent: cola` en `.board/tasks.yaml`, commit y push a la rama por defecto. Después despierta al mini PC (se apaga cuando no tiene trabajo y solo el tablero web avisa solo): `python3 <clon local de dhexen/tablero>/despertador-nas/despertar.py` (en Windows, `python`). Si no hay clon a mano, haz `git clone --depth 1 https://github.com/dhexen/tablero.git` en una carpeta temporal y lánzalo desde ahí. Si falla, dilo: la tarea esperará hasta que el mini PC se encienda por otro motivo.
