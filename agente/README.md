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

Se trabaja con Opus por defecto, para que el resultado sea como en una sesión de VS Code, y solo se baja de modelo cuando Opus ve que no hace falta:

- **Análisis**: siempre con `models.plan` (Opus por defecto). Si la tarea es de diagnóstico o consejo, razona antes sobre los síntomas e hipótesis. Asigna a cada subtarea su modelo (`model` en la subtarea, se ve en el tablero): Haiku para lo mecánico, Sonnet para ejecutar lo que el plan deja decidido, Opus para pensar, diagnosticar o diseñar.
- **Implementación por tramos**: las subtareas seguidas con el mismo modelo van en una ejecución, todas en la misma sesión de Claude (cada una ve lo anterior). Si todas van con el mismo modelo, una sola ejecución como antes. Si alguna fue con un modelo más barato, la última ejecución es de Opus: revisa toda la rama, corrige y escribe el informe (como último tramo si le toca, o en una revisión aparte).
- **Problemas por el camino**: si un tramo barato se encuentra algo que el plan no preveía (o acaba con error), no improvisa: lo explica en `problema` y Opus lo analiza en la misma sesión y rehace el plan (subtareas nuevas o cambiadas con su modelo), crea una tarea relacionada con sus subtareas y modelos si es grande, o te pregunta. Como mucho `max_replans` veces por ejecución (2); después lo remata Opus en la revisión final.
- `agent_model` guarda el modelo general de la tarea (el de las subtareas sin modelo y el de la última ejecución). Si en la ficha del tablero eliges un modelo a mano (campo `model`), ese hace toda la tarea, sin tramos. Si el propuesto no está en `models.allowed`, usa `models.default` (Opus). Un `config.json` con `"plan": "sonnet", "default": "sonnet"` (lo que traía el ejemplo antes) se toma como no elegido y usa Opus; para quedarte de verdad con Sonnet, pon otra combinación o fija el modelo en cada tarea desde el tablero.
- Se le pide que use subagentes con Haiku para buscar y explorar.
- El informe de la tarea dice qué modelo se usó y cuánto costó.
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
- Revisión independiente, como en VS Code: antes de acabar, Claude lanza un subagente (o la skill de revisión) que lee la petición y el diff sin sus conclusiones, y corrige lo que encuentre. Si el cambio tiene al menos `review_min_lines` líneas (40) y en el registro de la sesión no hay ningún subagente ni skill de revisión, el agente no la da por acabada y se lo pide, dentro de `max_continues`. Si tras esos intentos sigue sin revisión, la entrega igual (no es un error).
- No para a medias: si Claude acaba sin informe, con un error o con subtareas pendientes y sin preguntar nada, el agente le pide que siga (y que arregle el error o pregunte) hasta `max_continues` veces (3) antes de dejarla en error.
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

Esto es un cinturón, no una jaula: Claude corre con tu usuario y un comando enrevesado podría saltarse las reglas. Por eso el muro de verdad son el token sin Administration y la protección de ramas.

**Proteger las ramas principales.** `python3 proteger-ramas.py` usa tu sesión de `gh` (no `GH_TOKEN`) y activa en la rama principal y las ramas base «sin force-push» y «sin borrado», también para administradores. No exige pull requests, así que el tablero y el agente siguen funcionando. Prueba antes con `--probar`. Límite de GitHub: en repos **privados** solo se pueden proteger ramas con **GitHub Pro**. Sin Pro, solo queda protegido `tablero` (público).

**Avisos por ntfy.** En ntfy.sh quien conozca el tema puede leer tus avisos y mandarte avisos falsos. El tema solo está en `config.json` del PC, nunca en el repo, pero que sea largo y aleatorio:

```bash
python3 -c "import secrets; print('tablero-' + secrets.token_urlsafe(18))"
```

Si reservas el tema con una cuenta de ntfy, guarda el token de acceso como `NTFY_TOKEN=tk_…` en `secretos`. El agente lo manda como `Authorization: Bearer`. Al arrancar y en `--comprobar` avisa si el tema parece adivinable.

**Si no llegan los avisos.** Ejecuta `python3 agente.py --probar-aviso` (manda un aviso de inicio, uno de pregunta y uno de fin). Luego mira `journalctl --user -u tablero-agente | grep ntfy`: «Aviso ntfy enviado … HTTP 200» significa que ntfy lo aceptó y el fallo está en el móvil (suscripción a ese tema, ahorro de batería que retrasa la app ntfy, aviso silenciado o prioridad baja bloqueada en ajustes de Android). «No he podido avisar» indica el problema de red o de token.

**Si alguien entra en el PC** con tu usuario, tiene lo mismo que el agente: el token y los clones. Por eso importa que el token no tenga Administration y caduque. Si sospechas algo, revoca el token en GitHub › Settings › Developer settings y crea otro.

## Qué puede hacer (y en qué se parece a VS Code)

El agente lanza Claude Code con los mismos permisos que una sesión interactiva (`--dangerously-skip-permissions`):
shell, web, subagentes, tests. No está limitado a tareas sencillas. Las diferencias con VS Code son que nadie le
contesta a mitad (solo puede dejar preguntas «Decidir: …») y que corta a los `timeout_minutes`. Los prompts le piden
hacer la tarea completa (buscar, escribir, probar, comprobar) sin pedir permiso.
Además usa lo mismo que VS Code: `claude -p` carga el CLAUDE.md del repo, tus ajustes y skills de usuario, y los
prompts le piden razonar a fondo, invocar skills, delegar en subagentes (en paralelo si procede), revisar su propio
diff antes de acabar y diagnosticar los fallos en vez de recortar la tarea. Salvo que fijes `model` en la tarea, el modelo lo elige el análisis.

## Charla de la tarea

`agent_notes` acumula todos los informes del PC (y lo que pides con «Pedir cambios») separados por una línea `---`,
hasta unos 30.000 caracteres (se recortan los más antiguos; en el fichero van de antiguo a nuevo). Las entradas tuyas empiezan por `Tú · `. La ficha las
enseña como un hilo de más nuevo a más antiguo: lo último arriba y destacado, lo anterior plegado debajo.

## Peticiones nuevas en una tarea

Cuando pides cambios (o respondes) y aparecen cosas que no estaban, Claude las añade a `subtasks` de la tarea. Si una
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

## Diferencias reales con VS Code

Mismo binario, mismos permisos, mismo CLAUDE.md, ajustes y skills. Lo que cambia: no hay nadie para contestar a
mitad de tarea (solo «Decidir: …»), el corte a `timeout_minutes`, y no hay contexto del editor (archivo abierto,
selección, diagnósticos del IDE). El informe final ya no se pide «breve»: se pide con las mismas explicaciones que en VS Code.
