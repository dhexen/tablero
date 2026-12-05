# tablero

## Tablero de tareas

El estado del proyecto vive en `.board/tasks.yaml`. Es la única fuente de verdad sobre qué está hecho, a medias, pendiente o por revisar.

- Al empezar una sesión, lee `.board/tasks.yaml` antes de proponer trabajo.
- Al empezar una tarea, ponla en `status: en_curso`. Si no existe, créala con el siguiente `id` libre (`T-001`, `T-002`…).
- Al terminar de implementar algo, ponlo en `status: revision`, no en `hecho`. Solo pasa a `hecho` cuando yo lo dé por revisado.
- Si una sesión acaba con algo a medias, déjalo en `en_curso` y escribe en `notes` qué falta exactamente y por dónde seguir.
- Si aparece trabajo nuevo que no se va a hacer ahora, añádelo como `pendiente`.
- En cada cambio actualiza el campo `updated` de la tarea y el de la cabecera con la fecha de hoy.
- Estados válidos: `pendiente`, `en_curso`, `revision`, `hecho`. Títulos cortos, una línea.
- Haz commit de `.board/tasks.yaml` junto con el código al que se refiere.
