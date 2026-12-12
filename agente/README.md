# Agente del tablero

Servicio para un PC Linux que abre una conversación de Claude por cada tarea que le pasas desde el tablero. No reintenta y no crea tareas: cómo se hace cada una lo deciden las instrucciones de su proyecto. Solo revisa las tareas que tengan marcada «Revisión con Sonnet»: al acabar un turno con cambios, una conversación nueva los comprueba y añade al informe lo que vea, sin arreglar nada (modelo en `models.review`).

1. Creas la tarea, en pendiente. El tablero escribe `agent: cola` y enciende el mini PC; Claude la analiza en modo plan, sin cambiar nada, y deja el plan en la ficha (`agent: plan`). Puedes contestarle.
2. La pasas a «En curso»: Claude sigue la misma conversación y lo hace, en la rama `agente/<id>-<título>`.
3. Cuando para, acabada o con una pregunta, el agente sube la rama, abre el pull request y la pasa a `revision`.
4. La revisas tú: le das el visto bueno (se fusiona) o le contestas y vuelve a «En curso».

## Instalar

En el PC Linux, desde una sesión gráfica:

```bash
git clone https://github.com/dhexen/tablero.git ~/tablero
bash ~/tablero/agente/install.sh
```

Requisitos: `git` con permiso de push a tus repos, `python3`, `claude` con sesión iniciada; `code` y `gh` (con `gh auth login`) son opcionales pero recomendables.

Para que Claude trabaje sin supervisión necesita un token de larga duración: ejecuta `claude setup-token` y guarda la línea `CLAUDE_CODE_OAUTH_TOKEN=…` en `~/.config/tablero-agente/secretos`.

`install.sh` sube `cleanupPeriodDays` de Claude Code a 365 en `~/.claude/settings.json`: por defecto Claude Code borra las conversaciones que llevan 30 días sin tocarse, y sin ellas «Reintentar donde se quedó» y las respuestas empiezan de cero.

**Pasar el agente a otro PC.** Las conversaciones de Claude (`agent_session` de cada tarea) solo están en el PC donde se hicieron, en `~/.claude/projects/`. Al cambiar de PC, cópialas con el mismo usuario y la misma ruta de los repos (Claude busca la conversación por la carpeta en la que trabaja):

```bash
rsync -a --ignore-existing 'PC_VIEJO:.claude/projects/-home-dhexen-tablero-agente-repos-*' ~/.claude/projects/
```

Si falta alguna, el agente no falla: empieza una conversación nueva con la petición y lo que ya hay en la rama.

## Modelos

- Los planes van con `models.plan` (`opusplan`: Opus) y cada subtarea de un plan aprobado con `models.work` (`sonnet`). Lo demás, con el `model` del `.claude/settings.json` del proyecto (rama base) o, si no tiene, con `models.default`.
- **Subtareas.** Si el plan se puede partir, aparecen en la ficha: corrígelas y pulsa «Adelante». El PC las hace de una en una, cada una en una conversación nueva y con su commit; si una pregunta o falla, se para ahí y sigue al contestar. Cada subtarea recibe la tarea, la lista y lo contestado, no el plan: por eso cada línea debe bastarse sola, y la última del plan es «Comprobar la tarea entera». A la última subtarea el agente además le exige comprobar la tarea entera (`git diff` contra la base, y la prueba de punta a punta si la hay) antes de la marca `SUBTAREA HECHA`. Con más de `max_subtasks` (10) no se divide.
- Si en la ficha eliges un modelo a mano (campo `model`), ese la hace. El usado queda en `agent_model`.

## Día a día

- Ver qué hace: `journalctl --user -u tablero-agente -f`
- Comprobar la configuración: `python3 ~/tablero/agente/agente.py --comprobar`
- Configuración: `~/.config/tablero-agente/config.json` (repos, ramas base, tiempo máximo, aviso por ntfy, modelos). Tras cambiarla: `systemctl --user restart tablero-agente`.
- Avisos al móvil: plan listo, tarea empezada, lista para revisar y errores. Cada envío queda en el log y se reintenta 3 veces si falla la red.
- Probar el aviso al móvil: `python3 ~/tablero/agente/agente.py --probar-aviso` (necesita `ntfy_topic` en la configuración y la app ntfy suscrita a ese tema).
- Carpetas locales que algún repo usa con una ruta relativa (p. ej. `../rpg-books`): añádelas en `links` de la configuración, `{"rpg-books": "~/Documentos/proyecto/rol/rpg-books"}`, y el agente crea el enlace junto a sus copias de los repos al arrancar.
- Contestar o pedir cambios: desde la ficha. Sigue la misma conversación de Claude y la misma rama, y actualiza el mismo pull request.
- Coste y uso: cada tarea acumula `agent_cost` (USD aproximados, precio de API) y `agent_tokens`; el tablero los suma por proyecto y en total. El informe y el aviso de cada tarea dicen los tokens gastados y el uso restante de la suscripción (5 h y semanal), que Claude Code da en su salida `stream-json`. Ese uso también se publica en `uso.json` de la rama `uso` del repo del tablero (un solo commit que se reescribe) tras cada ejecución y, sin tareas, cada hora con una consulta mínima a Haiku (`usage_refresh_minutes`, 0 para desactivarla); el tablero lo enseña siempre arriba.
- Repos nuevos: cada 10 minutos busca repos de los mismos dueños con `.board/tasks.yaml` que no estén en `repos` (p. ej. los creados con «Añadir proyecto») y los añade solo; quedan en `~/.config/tablero-agente/repos-descubiertos.json`. Para que no toque alguno, ponlo en `ignore_repos`; para desactivarlo, `"discover_repos": false`.
- Varias a la vez: hasta `max_parallel` tareas (2 por defecto), de repos distintos. En el tablero se ve qué hace cada una (fase y últimas acciones de Claude, vía `estado.json` en la rama `uso`) y se puede parar con «Parar la tarea» (`agent_stop`). «Ver conversación» enseña toda la conversación de Claude en la tarea, como en VS Code (el agente la lee del registro de la sesión y la publica cada minuto).
- Si Claude se corta o se acaba el uso de la suscripción, la tarea queda en error y tú decides desde la ficha. Si la conversación ya no está en el PC, empieza otra con la petición y lo que haya en la rama.
- Órdenes colgadas: Claude trabaja sin los alias de tu shell (`CLAUDE_ENV_FILE` con `unalias -a`), y si da su resultado pero el proceso no se cierra en un minuto, el agente lo cierra con todo lo que lanzó.
- Se actualiza solo: cada 10 minutos hace `git pull` de este repo. Si hay versión nueva y está trabajando, deja de recoger tareas, espera a que acaben las que lleva y se reinicia; si está libre, se reinicia en el momento.

## Seguridad

Ver también [la sección de seguridad del README principal](../README.md#seguridad).

**El token del agente.** `GH_TOKEN` en `~/.config/tablero-agente/secretos` debe ser un token *fine-grained* limitado a los repos de `config.json` con solo estos permisos: **Contents: Read and write**, **Pull requests: Read and write** y **Metadata: Read-only**. **Sin Administration**, para que ni el agente ni quien robe el token pueda borrar repos, cambiarles la visibilidad o quitar la protección de ramas. Ponle caducidad (p. ej. 1 año). `install.sh` deja `secretos` y `config.json` legibles solo por tu usuario (`chmod 600`).

**Claude sin credenciales.** El agente hace push y abre los pull requests, pero Claude trabaja sin acceso a GitHub:
- no recibe `GH_TOKEN`, `NTFY_TOKEN` ni el agente SSH;
- `gh` ve una configuración vacía, sin sesión;
- git no tiene ayudante de credenciales ni puede preguntar contraseñas.

No hay órdenes bloqueadas (ya no existe `claude_deny`): va con `--dangerously-skip-permissions` y puede hacer lo mismo que en VS Code. Lo único que no tiene son tus credenciales de GitHub (el push y el pull request los hace el agente); `"claude_github": true` se las da. `python3 agente.py --comprobar` indica si Claude puede o no hacer push.

**Tareas que salen de otra.** Si una tarea lleva `related: T-x` y T-x tiene un pull request abierto en el mismo repo, su rama sale de la de T-x. Su pull request incluye los cambios de T-x.

**Cambios en otros repos.** Si una tarea pide tocar otro repo del agente (p. ej. desde una tarea de hellotalk, `proyectos.json` de dhexen/modelos), Claude trabaja en la copia de ese repo (`../<dueño>__<repo>`) con un worktree y una rama que se llama igual que la de la tarea. Al acabar, el agente sube esa rama con sus credenciales, abre el pull request en ese repo (o comenta el que ya hubiera) y pone el enlace en el informe y en el pull request de la tarea. Esos pull requests se apuntan en la tarea (`pr_otros`, enlaces separados por espacios) y, al pasarla a «Hecho», el tablero los fusiona junto con el suyo y borra sus ramas `agente/…`: no hay que subir ni fusionar nada a mano. Solo vale para repos que el agente conoce (`repos` o descubiertos). Los dos tokens tienen que llegar a esos repos: `GH_TOKEN` del PC para el push (al arrancar, el agente prueba un push `--dry-run` en cada repo y avisa por ntfy de los que no puede escribir) y el del tablero web para fusionar.

Esto es un cinturón, no una jaula: Claude corre con tu usuario y un comando enrevesado podría saltarse las reglas. Por eso el muro de verdad son el token sin Administration y la protección de ramas.

**Proteger las ramas principales.** `python3 proteger-ramas.py` usa tu sesión de `gh` (no `GH_TOKEN`) y activa en la rama principal y las ramas base «sin force-push» y «sin borrado», también para administradores. No exige pull requests, así que el tablero y el agente siguen funcionando. Prueba antes con `--probar`. Límite de GitHub: en repos **privados** solo se pueden proteger ramas con **GitHub Pro**. Sin Pro, solo queda protegido `tablero` (público).

**Avisos por ntfy.** En ntfy.sh quien conozca el tema puede leer tus avisos y mandarte avisos falsos. El tema solo está en `config.json` del PC, nunca en el repo, pero que sea largo y aleatorio:

```bash
python3 -c "import secrets; print('tablero-' + secrets.token_urlsafe(18))"
```

Si reservas el tema con una cuenta de ntfy, guarda el token de acceso como `NTFY_TOKEN=tk_…` en `secretos`. El agente lo manda como `Authorization: Bearer`. Al arrancar y en `--comprobar` avisa si el tema parece adivinable.

**Si no llegan los avisos.** Ejecuta `python3 agente.py --probar-aviso` (manda un aviso de inicio y uno de fin). Luego mira `journalctl --user -u tablero-agente | grep ntfy`: «Aviso ntfy enviado … HTTP 200» significa que ntfy lo aceptó y el fallo está en el móvil (suscripción a ese tema, ahorro de batería que retrasa la app ntfy, aviso silenciado o prioridad baja bloqueada en ajustes de Android). «No he podido avisar» indica el problema de red o de token.

**Si alguien entra en el PC** con tu usuario, tiene lo mismo que el agente: el token y los clones. Por eso importa que el token no tenga Administration y caduque. Si sospechas algo, revoca el token en GitHub › Settings › Developer settings y crea otro.

## Igual que una sesión de VS Code

El agente lanza Claude Code (`claude -p`, el mismo motor que la extensión) dentro de la copia del repo y con los mismos
permisos que una sesión interactiva (`--dangerously-skip-permissions`). Así carga lo mismo que VS Code en ese
proyecto: su `CLAUDE.md`, `.claude/settings.json`, hooks, skills y comandos, más los ajustes, skills y plugins de
usuario del `~/.claude` **del mini PC** (no los de tus otros equipos: hay que tenerlos instalados también allí).

La petición le llega con una nota mínima (`AWAY`, `WORK` y `PLAN` en `agente.py`): que no estás delante, en qué rama
trabaja y que no haga push. Lo que contestes después le llega tal cual.

Lo que sigue siendo distinto: no puede preguntarte a mitad (para y te pregunta), el corte a los `timeout_minutes` y que
no hay contexto del editor (archivo abierto, selección).

## Charla de la tarea

`agent_notes` acumula todos los informes del PC (y lo que le contestas) separados por una línea `---`,
hasta unos 30.000 caracteres (se recortan los más antiguos; en el fichero van de antiguo a nuevo). Las entradas tuyas empiezan por `Tú · `. La ficha las
enseña como un hilo de más nuevo a más antiguo: lo último arriba y destacado, lo anterior plegado debajo.

## Informe del PC en la ficha

La ficha ocupa toda la pantalla: a la izquierda la charla con el PC (lo más ancho) y a la derecha lo que se pidió,
el motivo, las subtareas, el modelo y «Mover a». En pantallas estrechas pasa a una sola columna.

El último mensaje se pinta con estado en una línea, chips (modelo y coste) y secciones plegables (con pocas secciones,
todas abiertas). Las secciones son `**Título**`, `## Título` o `- **Hecho:** …` (solo con títulos de informe: Hecho,
Comprobado, Decisiones, Próximos pasos, Qué revisar…). Dentro entiende Markdown:

- tablas (`| a | b |`), bloques de código con lenguaje, listas anidadas, citas, **negritas**, *cursivas*, `código` y enlaces;
- gráficos: un bloque ```chart con JSON (`{"type": "bar"|"line", "title", "unit", "data": [{"label", "value"}]}` o
  `"series": [{"name", "data": […]}]`, hasta 4 series) se dibuja como SVG con leyenda, tooltips y «Ver como tabla».
  Si el JSON no es válido se enseña como código.

Nunca se inserta HTML del informe (todo se construye con nodos de texto). Si pides mockups, el agente te da
directamente la URL de vista previa de la rama (htmlpreview.github.io) para abrirla antes de fusionar.
Los informes pueden llegar a 16.000 caracteres, el «Paso a paso» a 12.000 (cada frase hasta 700) y la charla a 60.000.

## Relevo entre Claude y Codex (T-034)

`"engines": ["claude", "codex"]` (por defecto solo `claude`): orden de preferencia. Si la herramienta de la conversación
no tiene cuota se usa la siguiente, con una conversación nueva y un traspaso (tarea, informes, commits de la rama,
lo contestado). `agent_engine` en la tarea dice de quién es `agent_session`. Un `model` fijado en la tarea manda
(`codex/<modelo>` es de Codex, el resto de Claude) y no cambia de herramienta. Si ninguna tiene cuota, la tarea espera en
la cola a la renovación más próxima (también si solo hay Claude: la tarea no pasa a `agent: error` por quedarse sin cuota,
y no se relanza antes de `resets_at`). Las revisiones también usan la que tenga cuota.

- **Cómo funciona:** `run_claude` y `run_codex` devuelven `limited` y `resets_at` cuando se acaba la cuota (5 h o semanal).
  El agente elige la primera herramienta de `engines` sin límite vigente; si no es la de `agent_engine`, empieza una
  conversación nueva con el traspaso. Planes, trabajo, subtareas (Codex también debe acabar con `SUBTAREA HECHA`),
  revisión y fusión pasan por esa misma elección.
- **Tablero:** `uso.json` lleva el uso de Claude en las claves de siempre (`five_hour`, `seven_day`) y el de Codex aparte, en
  `codex`. `agent_model` de lo hecho por Codex lleva el prefijo `codex/`.
- **Que Codex lea CLAUDE.md:** `codex_args` (por defecto) pasa `project_doc_fallback_filenames=["CLAUDE.md"]`; para sesiones
  interactivas, la misma línea en `~/.codex/config.toml`, o un `AGENTS.md` que diga «sigue CLAUDE.md».
- **Sesión interactiva:** no hay relevo automático; al llegar al límite abre `codex` en la misma carpeta. Las conversaciones
  no se pasan de una herramienta a otra: lo compartido es el repo (commits, rama, `.board/tasks.yaml`).

## Codex CLI (T-034)

Sesión iniciada con ChatGPT Plus (`codex login status`). **Ruta:** `codex` está en `~/.local/share/mise/installs/node/lts/bin`; en el PATH de ssh/del servicio solo suele estar el shim de mise (`~/.local/share/mise/shims/codex`). Al escribir `run_codex`, comprobar el PATH del servicio o fijar la ruta completa en la config (`"codex"`).

Instalado en el mini PC con `npm i -g @openai/codex` (versión probada: `codex-cli 0.177.3`; comprobar con `codex --version`).
Todavía no lo usa `agente.py`.

**Iniciar sesión (lo hace el usuario, una vez, en el mini PC):** `codex login --device-auth`
y seguir el enlace y el código desde cualquier otro dispositivo. Comprobar con `codex login status`.
Sin sesión, `codex exec` falla con «Not logged in». Alternativas: `codex login --with-api-key` (facturación por API, no la suscripción) o la variable `CODEX_API_KEY`.

**Opciones de `codex exec` en esta versión** (comprobadas con `--help`):

- Sesión nueva: `codex exec --json [-m MODELO] [-s SANDBOX] [-C DIR] "PROMPT"` (el prompt también puede ir por stdin, con `-`).
- Seguir una sesión: `codex exec resume [--json] [-m MODELO] SESION_ID "PROMPT"` (`--last` para la más reciente). **`resume` no acepta `-s`/`--sandbox`** ni `-C`: usa los de la sesión o los de la config.
- Sandbox: `-s read-only` (modo plan: no cambia nada), `-s workspace-write` (trabajar) o `-s danger-full-access`.
- Sin pedir permisos: la opción global `-a never` va **antes** de `exec` (`codex -a never exec …`; `exec` no la tiene propia), o `-c 'approval_policy="never"'` (que sirve también con `resume`). Con `never`, los fallos se devuelven al modelo sin preguntar. `--dangerously-bypass-approvals-and-sandbox` quita también el sandbox: solo si el PC ya está aislado.
- Modelo: `-m`. Otros: `--skip-git-repo-check`, `--ephemeral` (no guarda sesión), `-o FICHERO` (último mensaje), `--output-schema`, `--strict-config`, `--ignore-user-config`, `--add-dir`.
- Salida `--json`: una línea JSON por evento (`thread.started` con `thread_id`, `item.completed` con `agent_message`, `turn.completed` con `usage`, `error`/`turn.failed`). Ejemplos reales en `tests/fixtures/` (salvo el de límite; ver su README).
- Aviso de límite: el texto del binario es «You've hit your usage limit…» (varias variantes: Plus, Pro, admin). Puede incluir la hora de renovación.

**Que lea CLAUDE.md:** Codex lee `AGENTS.md` (y `AGENTS.override.md`). La opción `project_doc_fallback_filenames` existe en esta versión; en `$CODEX_HOME/config.toml` (por defecto `~/.codex/config.toml`):

```toml
project_doc_fallback_filenames = ["CLAUDE.md"]
```

Solo se usa si no hay `AGENTS.md` en esa carpeta. También se puede pasar por tarea con `-c 'project_doc_fallback_filenames=["CLAUDE.md"]'`.

**Aviso:** `CODEX_HOME` no puede estar bajo `/tmp` (Codex no puede crear sus ayudantes y avisa).

**Observado en la prueba real:** `codex -a never exec` seguía avisando de «configured to ask a human for approval» en `resume`; en `resume` usar `-c 'approval_policy="never"'`. Pasar `</dev/null` evita «Reading additional input from stdin». Los límites (5 h / semanal, `used_percent`, `resets_at`) no salen en `--json`: están en el evento `token_count` del fichero de sesión en `~/.codex/sessions/` (`tests/fixtures/codex_rate_limits.json`). Modelos disponibles: `~/.codex/models_cache.json` (`slug`).

**`run_codex` (T-034 3/6):** `agente.py` lo lanza como `codex <codex_args> -c approval_policy="never" exec --json -s <sandbox> [-m modelo] "prompt"` (o `exec resume … -c sandbox_mode="…" <id>`). Plan = `read-only`; trabajo = `codex_sandbox` (por defecto `workspace-write`). Config: `codex` (si no está en el PATH del servicio se busca en `~/.local/share/mise/installs/node/*/bin`), `codex_args` (por defecto que lea CLAUDE.md) y `models.codex` (equivalencia haiku/sonnet/opus/opusplan → modelo de Codex; un `model` «codex/xxx» usa xxx). Devuelve lo mismo que `run_claude` (coste 0: Codex no lo da); la cuota agotada sale como `limited` + `resets_at`, leído del texto «try again at …» o del fichero de sesión.
- **Uso de OpenAI:** `uso.json` lleva también `openai` con el uso de la suscripción de Codex/OpenAI (5 h y semana) si Codex está instalado y con sesión en el PC. Se refresca cada `usage_refresh_minutes` con una consulta mínima (`codex exec`) cuando no hay tareas en marcha; `"codex": ""` en la config lo desactiva.
