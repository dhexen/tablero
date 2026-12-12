# Instalar el harness rsc en un repo

Guía para la tarea «Instalar el harness» de cada repo. Se saca de lo hecho en hellotalk
(T-041 y T-042, y su `02-DOCS/wiki/harness/`). Léela desde `../dhexen__tablero/agente/harness/instalar.md`.
La tarea no publica nada: commits en la rama de la tarea, sin push, sin pull request, sin tocar `.board/`.

## Qué se instala

- **Versión fija 4.2.4** (`catalogVersion` de `.rsc.json`). Siempre `npx -y @ericrisco/rsc@4.2.4 …`, nunca `latest`.
- Solo para Claude: `--target claude`.
- En `.rsc.json`, a mano si hace falta tras el primer paso:
  - `"gitPermissions": false`
  - `"optOuts": ["auto-update", "gitmoji", "knowledge-sync", "ship-guard", "trunk-guard"]`
- Porqués de los `optOuts` (están en `02-DOCS/wiki/harness/decisions.md` de hellotalk):
  - `gitmoji`: los commits siguen en castellano y sin emoji.
  - `gitPermissions: false` y `ship-guard`: publicar lo hace el programa del tablero, no Claude.
  - `trunk-guard`: pregunta por la rama antes de cada cambio y en el mini PC nadie contesta.
  - `auto-update`: cambiaría la versión a mitad de una tarea; se actualiza con una tarea aparte.
  - `knowledge-sync`: sube documentación por su cuenta.
- Se quedan los worktrees, el freno de comandos peligrosos, las revisiones y la documentación.

## Pasos

1. Mira lo que ya hay: `.claude/` (skills, agentes, comandos, hooks, `settings.json`), `CLAUDE.md`, `.gitignore`.
   Nada de eso se borra ni se sobrescribe sin decirlo: lo que choque se apunta para la tarea de revisar
   (`revisar.md`), no se decide aquí.
2. Instalación inicial, sin preguntar al usuario (nadie contesta):
   `npx -y @ericrisco/rsc@4.2.4 onboard --target claude`
   (la ayuda de 4.2.4 también lista `install --profile <p>` y `add <id…>`). Si pide respuestas, elige software,
   solo Claude y el flujo «main». Hellotalk no dejó apuntado el comando literal: lo que sí está fijado es el
   resultado (`.rsc.json`, `settings.json`). Si el comando se comporta distinto, di qué hiciste.
3. Corrige `.rsc.json` a lo de arriba (versión, `gitPermissions`, `optOuts`) y repite
   `npx -y @ericrisco/rsc@4.2.4 sync --target claude`.
4. **`.gitignore`**: `.rsc/`, `.claude/skills/<cada skill instalada>`, `.claude/skills/.rsc-state.json`,
   `.claude/agents/<cada agente instalado>.md`, `.claude/commands/<cada comando del harness>.md` y los
   archivos locales de los hooks (`.claude/hooks/.avisos-harness`, `.avisos-harness.nuevo`). Esos archivos
   los monta cada ordenador con `sync`; en git van `.rsc.json`, `.claude/settings.json`,
   `.claude/rsc-bootstrap.mjs` y los hooks propios. Los comandos propios del repo (los que no son del harness) se quedan en git.
5. **CLAUDE.md**: añade la sección «Cómo se usa el harness aquí» (modelo: la de hellotalk). Debe decir:
   - Versión la de `.rsc.json`; se actualiza solo con una tarea pedida. **Si choca con el CLAUDE.md, manda el CLAUDE.md.**
   - **Publicar, no**: en una tarea del tablero, ni push, ni pull request, ni fusiones, ni `ship` o `/rsc-ship`.
     Que el harness diga que `main` está abierta no cambia esto.
   - **No tocar `.board/`**: lo lleva el tablero.
   - Worktrees permitidos: salen de la rama de la tarea y se fusionan en ella (en local) antes de acabar el turno.
   - El «Adelante» del tablero aprueba la especificación y el plan; nadie responde a mitad de tarea: si falta
     una decisión, se acaba el turno con la pregunta.
   - **Documento y revisión siempre que cambies código** (salvo un retoque de 3 líneas sin archivos nuevos):
     documento de seguimiento (skill `ftd`) antes del primer cambio, con su apartado `## Revisión`, y revisores
     de la skill `review` en otro contexto. Lo comprueba el hook (paso 6).
   - **Con subtareas, el documento y los revisores van solo en la última**, para no repetirlos en cada una;
     las anteriores se comprueban con las pruebas del repo.
   - Cuántos revisores: los que diga `npx -y @ericrisco/rsc@4.2.4 risk <archivos>` **sin pasarle `CLAUDE.md`,
     `.board/` ni `.claude/commands/`** (para el harness son riesgo alto y saltaría siempre). Si falla, un
     revisor. Nivel 0 ninguno, 1 uno, 2 tres y especificación. Cambiar normas de `CLAUDE.md`,
     `settings.json` o un hook es siempre nivel 2.
   - Commits en el castellano y formato que ya use el repo.
6. **Hook de documento y revisión**: copia `.claude/hooks/harness.sh` de hellotalk
   (`git -C ../dhexen__hellotalk show origin/main:.claude/hooks/harness.sh`) y dale permiso de ejecución.
   Adáptalo al repo: la extensión del código (`\.(ts|tsx|js|…)$`) y las rutas excluidas (`02-DOCS/`, `01-TOOLS/`…),
   y dónde está el documento (`02-DOCS/wiki/ftd/`; si el repo no usa esa carpeta, la de su `CLAUDE.md`).
   Regístralo en `.claude/settings.json` en el evento `Stop`, junto a los hooks que ya haya (y el de pruebas
   del repo, si lo tiene). Avisa dos veces por versión del código y luego suelta; solo mira que «Revisión» diga algo.
   Si el repo no tiene código (libros, notas), dilo y no pongas el hook.
7. Si el repo ya tenía `model` en `.claude/settings.json`, respétalo (en hellotalk es `opusplan`).
8. Documenta en `02-DOCS/wiki/harness/` (o la carpeta de documentación del repo) `decisions.md` con los
   cambios respecto al harness de fábrica, y `actualizar.md` (cómo pasar a otra versión: `sync` con la
   versión pedida, repasar `git diff`, repetir `sync`, pruebas). Copia el de hellotalk adaptándolo.

## Cómo se comprueba

- Repite el mismo `sync`: la segunda vez `git status` no debe mostrar cambios nuevos.
- `git status`: no hay `.rsc/` ni skills sueltas en lo que se va a subir; `.rsc.json` dice 4.2.4, `gitPermissions: false` y los 5 `optOuts`.
- `.claude/settings.json` sigue válido (JSON), con los hooks que ya tenía el repo y sin permisos nuevos de push.
- Prueba el hook: con un cambio de código de más de 3 líneas y sin documento, `bash .claude/hooks/harness.sh </dev/null`
  debe acabar con código 2 y el aviso; sin cambios de código, con 0.
- Las pruebas del repo, las que diga su CLAUDE.md, pasan igual que antes.
- Resumen final en castellano sencillo: qué cambia al trabajar y qué instrucciones del harness chocan con el CLAUDE.md
  (las decisiones sobre eso las tomará la tarea de revisar).
