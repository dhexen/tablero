# tablero

Tablero kanban de las tareas de tus repos. Cada repo tiene su `.board/tasks.yaml` y la página (GitHub Pages) los lee y los edita con la API de GitHub. El agente de `agente/` abre en el mini PC una conversación de Claude por cada tarea: al crearla prepara el plan, al pasarla a «En curso» la hace, y tú revisas y das el visto bueno. Ver [agente/README.md](agente/README.md).

**Adjuntos:** al crear una tarea o al contestar (también pegando capturas con Ctrl+V) se pueden subir archivos (máx. 5 MB). Van a `.board/adjuntos/<id>/` del repo, así que en un repo público serían públicos; el agente se los pasa a Claude.

## Seguridad

**¿Quién puede ver y tocar el tablero?** La página es estática y pública, pero sola no enseña nada: sin token no lee ningún repo. El token de GitHub se pega en «Configurar», se guarda solo en ese navegador y solo se envía a api.github.com. No hay contraseña: tus dispositivos son la llave.

**¿Puede otra persona crear o mover tareas, o lanzar al agente?** No. Para escribir en `tasks.yaml` hace falta permiso de escritura en el repo, y en tus repos solo lo tienes tú, aunque sean públicos. Un desconocido puede abrir *issues* o *pull requests*, pero no hacer push. El agente solo hace caso a lo que hay en la rama principal, y no fusiona nada. Así que solo tú, o quien tenga tu token o tu cuenta, puede poner una tarea en cola. Mantenlo así: no añadas colaboradores con permiso de escritura a los repos del tablero.

**¿Qué se ve en un repo público?** Todo su contenido, también `tasks.yaml` (títulos, descripciones, notas e informes del agente). Por eso el único repo público es `tablero` y los proyectos (kanji-srs, test, washitsu…) son privados: GitHub › repo › Settings › Danger Zone › Change visibility. No escribas secretos en las tareas.

**¿Se ve el tema de ntfy en el código?** No. El tema y los tokens están solo en el PC, en `~/.config/tablero-agente/config.json` y `secretos`, nunca en el repo.

**¿Puede el agente borrar mis proyectos?** Claude trabaja sin credenciales de GitHub y con las órdenes peligrosas bloqueadas. El agente solo hace push normal de ramas y del tablero. Lo que limita el daño si alguien entra en el PC o roba el token es el propio token: debe ser *fine-grained*, solo para esos repos, sin permiso de Administration (no puede borrar repos) y con caducidad. Detalles y script para proteger las ramas principales en [agente/README.md](agente/README.md#seguridad).

**Añadir proyecto:** el botón «+ Añadir proyecto» crea un repo nuevo en tu GitHub (con `.board/tasks.yaml` y `CLAUDE.md` iniciales) y lo añade al tablero. Crear repos exige un token **clásico** con permiso `repo`; un token «fine-grained» no puede.
