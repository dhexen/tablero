# Revisar el harness ya instalado en un repo

Guía para la tarea «Revisar el harness» (la B de cada repo, con `related` a la de instalar).
Léela desde `../dhexen__tablero/agente/harness/revisar.md`. Es solo análisis: **no cambies nada**
(ni archivos ni `CLAUDE.md`) hasta que el usuario conteste. Las decisiones las preguntas en tu mensaje.

## Qué mirar

Compara tres cosas del repo:

1. **Lo que instaló el harness**: `.rsc.json` (skills, agentes), `.claude/skills/`, `.claude/agents/`,
   `.claude/commands/` y los hooks de `.claude/settings.json`.
2. **El `CLAUDE.md`** del repo y su sección «Cómo se usa el harness aquí» (instalar.md, paso 5).
3. **Lo que el repo ya tenía** en `.claude/`: skills propias, comandos, hooks propios (`git log` de `.claude/`
   te dice qué era anterior al harness). Ejemplos: ani-web-arr, dokugaku-web y tokiotokioto-web ya tienen skills propias.

## Qué sacar

Una lista, cada punto con el archivo y la frase concreta de cada lado, en tres grupos:

- **Duplicado**: dos cosas que hacen lo mismo (una skill propia y otra del harness, dos formas de revisar,
  dos sitios donde se apunta el trabajo).
- **Se contradice**: instrucciones opuestas (el harness dice «ship», el CLAUDE.md «no publiques»; formato de commit;
  dónde se escribe la documentación; quién decide el modelo; trunk/ramas; preguntar al usuario en mitad de la tarea).
  Recuerda que, si chocan, manda el CLAUDE.md, pero hay que decir si la regla del harness queda inútil o confusa.
- **No encaja con el tipo de proyecto**: skills o agentes de código en un repo de libros, notas o contenido
  (libros, washitsu…); skills de un framework que el repo no usa; hooks que cuestan tiempo sin aportar.

También comprueba: que cada skill propia sigue siendo la que se ve (no la pisa una del harness con el mismo nombre),
que los hooks no se estorban (orden y tiempos en `Stop`), y que el hook de documento y revisión se adapta al repo
(extensiones, carpetas).

## Cómo contestar

- Para cada punto, 2-3 opciones con lo que pasa en cada una (por ejemplo: quedarse con la propia / con la del
  harness / fundirlas; quitar la skill del harness con `optOuts` o de `.rsc.json`; reescribir la regla del CLAUDE.md).
  Una recomendada, con el motivo.
- Acaba el mensaje con las preguntas numeradas, que se contesten con un número por punto.
- Cuando el usuario conteste, aplica solo lo elegido, comprueba como en instalar.md («Cómo se comprueba»)
  y, si cambias algo del harness, repite el `sync` para confirmar que no cambia nada más.
- Si no hay duplicados ni contradicciones, dilo claramente y no inventes puntos.
