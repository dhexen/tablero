# Fixtures de Codex CLI

Codex 0.177.3 no tenía sesión iniciada al prepararlas (`codex login` lo hace el usuario),
así que **no son capturas reales**: están escritas según el formato JSONL documentado de
`codex exec --json` (eventos `thread.started`, `turn.started`, `item.*`, `turn.completed`,
`error`, `turn.failed`). Hay que validarlas con una salida real en cuanto haya sesión
(`codex exec --json "di hola" > x.jsonl`) y corregirlas si difieren.

- `codex_exec_nueva.jsonl`: sesión nueva. El id está en `thread.started.thread_id`; el mensaje final,
  en el último `item.completed` con `item.type == "agent_message"` (`item.text`); los tokens,
  en `turn.completed.usage` (`input_tokens`, `cached_input_tokens`, `output_tokens`).
- `codex_exec_resume.jsonl`: `codex exec resume <id> "..."`; mismo formato y mismo `thread_id`.
- `codex_exec_limite.jsonl`: cuota agotada. Llega un `error` y un `turn.failed` con el texto
  «You've hit your usage limit… try again at <hora>». No hay `turn.completed`.
  La hora del texto es local y sin fecha; el límite real puede traer otro texto.
