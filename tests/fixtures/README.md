# Fixtures de Codex CLI

Codex 0.177.3, plan Plus, 12/12/2026.

- `codex_exec_nueva.jsonl`: **real**. `codex -a never exec -s read-only --json -c 'project_doc_fallback_filenames=["CLAUDE.md"]' "…"`.
  El id está en `thread.started.thread_id`; los mensajes son `item.completed` con `item.type == "agent_message"`
  (`phase`: `commentary` o `final_answer`: el final es el de `final_answer`); los tokens, en `turn.completed.usage`
  (`input_tokens` incluye `cached_input_tokens`; no trae coste en dinero ni modelo).
- `codex_exec_resume.jsonl`: **real**. `codex exec resume --json -c 'approval_policy="never"' -c 'sandbox_mode="read-only"' <id> "…"`; mismo `thread_id`.
- `codex_rate_limits.json`: **real**, sacado de un evento `token_count` del fichero de sesión
  (`~/.codex/sessions/AAAA/MM/DD/rollout-…-<id>.jsonl`, `payload.rate_limits`). `--json` NO emite los límites: hay que leerlos de ahí.
  `primary` = ventana de 5 h (`window_minutes: 300`), `secondary` = semanal (10080); `used_percent` y `resets_at` (epoch s);
  `rate_limit_reached_type` es null mientras hay cuota.
- `codex_exec_limite.jsonl`: **NO real** (no se puede provocar la cuota agotada). Escrito según el texto «You've hit your usage limit…»
  que hay en el binario: un `error` y un `turn.failed`, sin `turn.completed`. La hora «try again at …» es inventada; revisar con un caso real.
