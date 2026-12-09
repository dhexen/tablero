# Agente del tablero

Servicio para un PC Linux que trabaja solo en las tareas que pasas a «En curso» desde el tablero.

1. El tablero escribe `agent: cola` en la tarea.
2. El agente (cada minuto) la ve, la marca `agent: trabajando`, crea la rama `agente/<id>-<título>`, abre VS Code y lanza Claude Code sin supervisión.
3. Claude trabaja en esa rama como en una sesión de VS Code (ver «Igual que una sesión de VS Code»).
4. Al acabar sube la rama, abre un pull request y pasa la tarea a `status: revision` con `agent: hecho` (o `error`), `pr` y `agent_notes` (la respuesta final de Claude).

Nunca la pasa a `hecho`: eso lo decides tú tras revisar el pull request.

## Instalar

En el PC Linux, desde una sesión gráfica:

```bash
git clone https://github.com/dhexen/tablero.git ~/tablero
bash ~/tablero/agente/install.sh
```

Requisitos: `git` con permiso de push a tus repos, `python3`, `claude` con sesión iniciada; `code` y `gh` (con `gh auth login`) son opcionales pero recomendables.

Para que Claude trabaje sin supervisión necesita un token de larga duración: ejecuta `claude setup-token` y guarda la línea `CLAUDE_CODE_OAUTH_TOKEN=…` en `~/.config/tablero-agente/secretos`.

`install.sh` sube `cleanupPeriodDays` de Claude Code a 365 en `~/.claude/settings.json`: por defecto Claude Code borra las conversaciones que llevan 30 días sin tocarse, y sin ellas «Reintentar donde se quedó» y «Pedir cambios al PC» empiezan de cero.

**Pasar el agente a otro PC.** Las conversaciones de Claude (`agent_session` de cada tarea) solo están en el PC donde se hicieron, en `~/.claude/projects/`. Al cambiar de PC, cópialas con el mismo usuario y la misma ruta de los repos (Claude busca la conversación por la carpeta en la que trabaja):

```bash
rsync -a --ignore-existing 'PC_VIEJO:.claude/projects/-home-dhexen-tablero-agente-repos-*' ~/.claude/projects/
```

Si falta alguna, el agente no falla: empieza una conversación nueva con la petición y lo que ya hay en la rama.

## Modelos

- Claude trabaja con el `model` del `.claude/settings.json` del proyecto (rama base) o, si no tiene, con `models.default` (`opusplan`), como una sesión de VS Code. Con `opusplan`, al empezar una tarea el agente lanza a Claude en modo plan (Opus, solo lectura) y después retoma esa sesión para ejecutarlo (Sonnet); lo hace el agente porque sin nadie delante Claude no puede entrar solo en modo plan. Al retomar tras una respuesta o un cambio pedido no se vuelve a planificar. Dentro de la sesión delega en subagentes más baratos cuando le conviene, igual que en VS Code, siguiendo la pauta de modelos del `CLAUDE.md`.
- Si en la ficha del tablero eliges un modelo a mano (campo `model`), ese hace la tarea. El modelo usado queda en `agent_model` y se ve en la tarjeta; el informe dice cuánto costó.
- Revisión final: si la tarea ha cambiado código (no solo textos), Opus (`models.review`) la revisa en una conversación nueva: pasa los tests y comprueba lo pedido, sin arreglar nada (lo que toque se descarta). Si ve fallos, los arregla la sesión que hizo el trabajo y se vuelve a revisar, hasta `review_rounds` veces (2). El resultado sale en el informe, con lo comprobado y lo que no se pudo comprobar. No se revisa si en la ficha eliges Haiku o Sonnet. Para desactivarla: `"review": false`.
- `models.plan` ya no se usa. Las tareas empezadas con otro modelo lo conservan al retomarlas.
- Al arrancar, el agente deja una pauta de modelos en el `CLAUDE.md` de la rama por defecto de cada repo, entre marcas `<!-- modelos: … -->`, para que también la sigan las sesiones que abres a mano. Si cambia la pauta en `agente.py`, se actualiza sola; lo que hay fuera de las marcas no lo toca. Para desactivarlo: `"model_guide": false`.

## Día a día

- Ver qué hace: `journalctl --user -u tablero-agente -f`
- Comprobar la configuración: `python3 ~/tablero/agente/agente.py --comprobar`
- Configuración: `~/.config/tablero-agente/config.json` (repos, ramas base, tiempo máximo, aviso por ntfy, modelos). Tras cambiarla: `systemctl --user restart tablero-agente`.
- Avisos: al empezar una tarea (prioridad alta), al dejar preguntas (máxima prioridad) y, si siguen sin responder, un recordatorio cada `recordatorio_minutos` (60; 0 lo desactiva). Cada envío queda en el log y se reintenta 3 veces si falla la red. Los recordatorios se pierden si el servicio se reinicia.
- Probar el aviso al móvil: `python3 ~/tablero/agente/agente.py --probar-aviso` (necesita `ntfy_topic` en la configuración y la app ntfy suscrita a ese tema).
- Carpetas locales que algún repo usa con una ruta relativa (p. ej. `../rpg-books`): añádelas en `links` de la configuración, `{"rpg-books": "~/Documentos/proyecto/rol/rpg-books"}`, y el agente crea el enlace junto a sus copias de los repos al arrancar.
- Pedir cambios: en una tarea en revisión con pull request, la ficha del tablero tiene «Pedir cambios al PC». El agente sigue en la misma rama y conversación de Claude, y actualiza el mismo pull request.
- Volver a «En curso»: si la tarea tiene un pull request abierto, el agente sigue en su rama (no empieza otra) y Claude parte de lo hecho.
- Coste y uso: cada tarea acumula `agent_cost` (USD aproximados, precio de API) y `agent_tokens`; el tablero los suma por proyecto y en total. El informe y el aviso de cada tarea dicen los tokens gastados y el uso restante de la suscripción (5 h y semanal), que Claude Code da en su salida `stream-json`. Ese uso también se publica en `uso.json` de la rama `uso` del repo del tablero (un solo commit que se reescribe) tras cada ejecución y, sin tareas, cada hora con una consulta mínima a Haiku (`usage_refresh_minutes`, 0 para desactivarla); el tablero lo enseña siempre arriba.
- Repos nuevos: cada 10 minutos busca repos de los mismos dueños con `.board/tasks.yaml` que no estén en `repos` (p. ej. los creados con «Añadir proyecto») y los añade solo; quedan en `~/.config/tablero-agente/repos-descubiertos.json`. Para que no toque alguno, ponlo en `ignore_repos`; para desactivarlo, `"discover_repos": false`.
- Varias a la vez: hasta `max_parallel` tareas (2 por defecto), de repos distintos. En el tablero se ve qué hace cada una (fase y últimas acciones de Claude, vía `estado.json` en la rama `uso`) y se puede parar con «Parar la tarea» (`agent_stop`). «Ver conversación» enseña toda la conversación de Claude en la tarea, como en VS Code (el agente la lee del registro de la sesión y la publica cada minuto). Las subtareas se van marcando mientras trabaja: Claude apunta su avance en `.agente-progreso.json` y el agente lo sube al tablero cada minuto.
- Lo aprendido: al acabar cada tarea, Claude propone notas para las siguientes (cómo se prueban las cosas, rarezas del entorno…) y el agente las apunta en «Notas del agente» del CLAUDE.md de la rama base (`learn`, máximo `max_learned_notes`). Si una nota está mal, bórrala sin más.
- No para a medias: si Claude acaba sin informe, con un error o con subtareas pendientes y sin preguntar nada, el agente le pide que siga (y que arregle el error o pregunte) hasta `max_continues` veces (3) antes de dejarla en error. Si se acaba el uso de la suscripción («hit your 5-hour limit», «out of usage credits») no insiste: la deja en error para reintentarla cuando se renueve. Si la sesión guardada de Claude ya no está en el PC («No conversation found»), empieza una conversación nueva con la petición y lo que ya hay en la rama.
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

**Tareas que salen de otra.** Las tareas nuevas que propone Claude llevan `related: T-x`. Si T-x tiene un pull request abierto en el mismo repo, la rama de la nueva sale de la de T-x en vez de la rama base: no hay que fusionar T-x para que la siguiente pueda seguir. Su pull request incluye los cambios de T-x (lo dice el informe) y, con el método merge, fusionarlo deja también fusionado el de T-x. Las subtareas «Ampliado en T-x: …» de la tarea de origen son apuntes; el tablero las cierra cuando T-x pasa a Hecho.

**Cambios en otros repos.** Si una tarea pide tocar otro repo del agente (p. ej. desde una tarea de hellotalk, `proyectos.json` de dhexen/modelos), Claude trabaja en la copia de ese repo (`../<dueño>__<repo>`) con un worktree y una rama que se llama igual que la de la tarea. Al acabar, el agente sube esa rama con sus credenciales, abre el pull request en ese repo (o comenta el que ya hubiera) y pone el enlace en el informe y en el pull request de la tarea. Esos pull requests se apuntan en la tarea (`pr_otros`, enlaces separados por espacios) y, al pasarla a «Hecho», el tablero los fusiona junto con el suyo y borra sus ramas `agente/…`: no hay que subir ni fusionar nada a mano. Solo vale para repos que el agente conoce (`repos` o descubiertos). Los dos tokens tienen que llegar a esos repos: `GH_TOKEN` del PC para el push (al arrancar, el agente prueba un push `--dry-run` en cada repo y avisa por ntfy de los que no puede escribir) y el del tablero web para fusionar.

Esto es un cinturón, no una jaula: Claude corre con tu usuario y un comando enrevesado podría saltarse las reglas. Por eso el muro de verdad son el token sin Administration y la protección de ramas.

**Proteger las ramas principales.** `python3 proteger-ramas.py` usa tu sesión de `gh` (no `GH_TOKEN`) y activa en la rama principal y las ramas base «sin force-push» y «sin borrado», también para administradores. No exige pull requests, así que el tablero y el agente siguen funcionando. Prueba antes con `--probar`. Límite de GitHub: en repos **privados** solo se pueden proteger ramas con **GitHub Pro**. Sin Pro, solo queda protegido `tablero` (público).

**Avisos por ntfy.** En ntfy.sh quien conozca el tema puede leer tus avisos y mandarte avisos falsos. El tema solo está en `config.json` del PC, nunca en el repo, pero que sea largo y aleatorio:

```bash
python3 -c "import secrets; print('tablero-' + secrets.token_urlsafe(18))"
```

Si reservas el tema con una cuenta de ntfy, guarda el token de acceso como `NTFY_TOKEN=tk_…` en `secretos`. El agente lo manda como `Authorization: Bearer`. Al arrancar y en `--comprobar` avisa si el tema parece adivinable.

**Si no llegan los avisos.** Ejecuta `python3 agente.py --probar-aviso` (manda un aviso de inicio, uno de pregunta y uno de fin). Luego mira `journalctl --user -u tablero-agente | grep ntfy`: «Aviso ntfy enviado … HTTP 200» significa que ntfy lo aceptó y el fallo está en el móvil (suscripción a ese tema, ahorro de batería que retrasa la app ntfy, aviso silenciado o prioridad baja bloqueada en ajustes de Android). «No he podido avisar» indica el problema de red o de token.

**Si alguien entra en el PC** con tu usuario, tiene lo mismo que el agente: el token y los clones. Por eso importa que el token no tenga Administration y caduque. Si sospechas algo, revoca el token en GitHub › Settings › Developer settings y crea otro.

## Igual que una sesión de VS Code

El agente lanza Claude Code (`claude -p`, el mismo motor que la extensión) dentro de la copia del repo y con los mismos
permisos que una sesión interactiva (`--dangerously-skip-permissions`). Así carga lo mismo que VS Code en ese
proyecto: su `CLAUDE.md`, `.claude/settings.json`, hooks, skills y comandos, más los ajustes, skills y plugins de
usuario del `~/.claude` **del mini PC** (no los de tus otros equipos: hay que tenerlos instalados también allí).

La petición le llega casi tal cual, con un envoltorio mínimo (`RULES` e `IMPLEMENT` en `agente.py`): que trabaja sin
nadie delante, cómo dejarte preguntas en el tablero, que no toque `tasks.yaml` ni haga push, y que termine con su
respuesta final (la misma que daría en VS Code) y un pequeño JSON para el agente. No hay fase de análisis ni formato
de informe impuesto: cómo hacer la tarea lo decide Claude con lo que el proyecto tenga configurado.

Lo que sigue siendo distinto: nadie le contesta a mitad (solo puede dejar preguntas «Decidir: …» y esperar), el corte
a los `timeout_minutes` y que no hay contexto del editor (archivo abierto, selección).

## Charla de la tarea

`agent_notes` acumula todos los informes del PC (y lo que pides con «Pedir cambios») separados por una línea `---`,
hasta unos 30.000 caracteres (se recortan los más antiguos; en el fichero van de antiguo a nuevo). Las entradas tuyas empiezan por `Tú · `. La ficha las
enseña como un hilo de más nuevo a más antiguo: lo último arriba y destacado, lo anterior plegado debajo.

## Peticiones nuevas en una tarea

Si Claude lleva una lista de pasos en `.agente-progreso.json`, el agente la sube a `subtasks` de la tarea. Si una
petición es demasiado grande para esa tarea, el agente crea una tarea aparte en `pendiente` con todo lo pedido
(`description`, `why`, `related: T-001`) y de id `T-001b`, `T-001c`… (campo `tareas_nuevas` del JSON final), y deja en
la tarea original una subtarea «Ampliado en T-001b: …». Esto vale para todos los repos del tablero: la configuración
del agente (`config.json`) es única y no hay bloqueos de órdenes por proyecto.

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
