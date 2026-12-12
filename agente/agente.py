#!/usr/bin/env python3
"""Agente del tablero: abre una conversación de Claude por cada tarea que se le pasa desde el tablero.

Cada minuto mira el .board/tasks.yaml de cada repo (rama por defecto en GitHub). Cuando encuentra una tarea con
`agent: cola`, lanza Claude Code en ese proyecto, con sus propias instrucciones (CLAUDE.md, skills, hooks…):

  - tarea en `pendiente`: Claude solo prepara el plan (modo plan, sin cambiar nada). Queda en la ficha, con
    `agent: plan`, y la tarea sigue en pendiente;
  - tarea en `en_curso`: Claude trabaja en la rama `agente/<id>-<título>`. Cuando para, acabada o con una pregunta, el
    agente sube la rama, abre el pull request y pasa la tarea a `status: revision`.

Todo es la misma conversación: lo que se contesta en la ficha le llega tal cual. El agente no revisa, no reintenta y no
crea tareas.
Uso:  python3 agente.py            (bucle, lo arranca el servicio de systemd)
      python3 agente.py --comprobar (revisa configuración, repos, claude, gh y VS Code)
      python3 agente.py --una-vez   (una sola pasada, para pruebas)
      python3 agente.py --probar-aviso (manda un aviso de prueba por ntfy)
"""
import datetime
import glob
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.expanduser(os.environ.get("TABLERO_AGENTE_CONFIG", "~/.config/tablero-agente/config.json"))
# Variables secretas para Claude (p. ej. CLAUDE_CODE_OAUTH_TOKEN=… de «claude setup-token»), una por línea.
SECRETS_PATH = os.path.join(os.path.dirname(CONFIG_PATH), "secretos")
BOARD = ".board/tasks.yaml"
ARCHIVE = ".board/hecho.yaml"   # tareas hechas hace días, fuera de tasks.yaml para que leerlo gaste menos
DEFAULTS = {
    "repos": [],                 # ["usuario/repo", …]
    "bases": {},                 # {"usuario/repo": "rama"}: de qué rama sale el trabajo si no es la por defecto
    "workdir": "~/tablero-agente",
    "interval_seconds": 60,
    "timeout_minutes": 120,
    "open_vscode": True,
    "claude": "claude",
    "claude_args": ["--dangerously-skip-permissions"],
    # Codex CLI (T-034), el relevo de Claude cuando se acaba su cuota. `codex` puede ser la ruta completa (si no
    # está en el PATH del servicio se busca en mise). Los `codex_args` van antes de «exec»; por defecto, que lea CLAUDE.md.
    "codex": "codex",
    "codex_home": "",            # carpeta de Codex para leer su uso; vacío: $CODEX_HOME o ~/.codex
    "codex_args": ["-c", 'project_doc_fallback_filenames=["CLAUDE.md"]'],
    # Herramientas en orden de preferencia. Sin «codex» la cuota agotada de Claude solo hace esperar a la renovación.
    "engines": ["claude"],
    "codex_sandbox": "workspace-write",   # al trabajar; en modo plan siempre read-only
    "code": "code",
    "ntfy_topic": "",            # opcional: aviso al móvil vía https://ntfy.sh/<tema>
    "self_update": True,         # hace git pull del repo tablero y se reinicia si hay versión nueva
    "clone_url": "https://github.com/{repo}.git",
    # Carpetas locales (no están en GitHub) que algún repo usa con una ruta relativa como «../rpg-books»:
    # {"rpg-books": "~/Documentos/proyecto/rol/rpg-books"} crea ese enlace junto a las copias del agente.
    "links": {},
    # Modelo con el que trabaja Claude (como el de una sesión de VS Code; dentro, Claude delega en subagentes más
    # baratos cuando le conviene). El campo `model` de la tarea (puesto desde el tablero) manda siempre. Si no hay:
    # los planes van con `plan` (con «opusplan», Opus), cada subtarea de un plan aprobado con `work`, y el resto con el
    # `model` del .claude/settings.json del proyecto o, si no tiene, con `default`.
    "models": {"default": "opusplan", "plan": "opusplan", "work": "sonnet",
               "allowed": ["haiku", "sonnet", "opus", "opusplan"], "review": "sonnet",
               # Qué modelo de Codex hace de cada uno de Claude (sin entrada: el de Codex por defecto)
               "codex": {"haiku": "gpt-5.6-luna", "sonnet": "gpt-5.6-terra", "opus": "gpt-5.6-sol",
                         "opusplan": "gpt-5.6-sol"}},
    "max_subtasks": 10,          # un plan con más subtareas que estas no se divide
    # Claude trabaja sin credenciales de GitHub (el push y el pull request los hace el agente). No hay lista de órdenes bloqueadas:
    # Claude puede hacer lo mismo que en VS Code. "claude_github": true le da además tus credenciales de GitHub.
    "claude_github": False,
    "ntfy_token": "",            # opcional: token de acceso de ntfy (mejor como NTFY_TOKEN=… en secretos)
    # Uso de la suscripción (5 h y semanal) para el tablero: se publica en uso.json de la rama «usage_branch» del
    # repo «usage_repo» (vacío: el de la lista llamado «tablero»), tras cada ejecución de Claude y, si no hay
    # trabajo, cada «usage_refresh_minutes» con una consulta mínima a Haiku (0 = solo tras las tareas).
    "usage_repo": "",
    "usage_branch": "uso",
    "usage_refresh_minutes": 60,
    # Tareas a la vez, siempre de repos distintos (del mismo repo, de una en una para que no se pisen).
    "max_parallel": 2,
    # Cada 10 min busca repos de los mismos dueños con .board/tasks.yaml que no estén en «repos» (p. ej. los creados
    # con «Añadir proyecto» en el tablero) y los añade; se guardan en repos-descubiertos.json. «ignore_repos» los excluye.
    "discover_repos": True,
    "ignore_repos": [],
    # Días sin tocarse tras los que una tarea hecha pasa a .board/hecho.yaml (0 = nunca).
    "archive_days": 3,
}

# Variables con credenciales de GitHub que no hereda Claude.
GITHUB_SECRETS = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GIT_ASKPASS",
                  "SSH_AUTH_SOCK")


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def today():
    return datetime.date.today().isoformat()


def load_config():
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    except FileNotFoundError:
        sys.exit(f"No existe {CONFIG_PATH}. Ejecuta install.sh o copia config.ejemplo.json ahí.")
    cfg["workdir"] = os.path.expanduser(cfg["workdir"])
    cfg["models"] = {**DEFAULTS["models"], **(cfg.get("models") or {})}
    cfg["repos"] = list(cfg["repos"])
    for r in load_discovered():
        if r not in cfg["repos"] and r not in (cfg.get("ignore_repos") or []):
            cfg["repos"].append(r)
    return cfg


DISCOVERED_PATH = os.path.join(os.path.dirname(CONFIG_PATH), "repos-descubiertos.json")
DISCOVERY = {"negative": {}, "last": 0.0}   # repo -> cuándo vi que no tiene tablero


def load_discovered():
    try:
        with open(DISCOVERED_PATH, encoding="utf-8") as f:
            return [str(r) for r in json.load(f)]
    except (OSError, ValueError):
        return []


def discover_repos(cfg):
    """Repos de los mismos dueños con .board/tasks.yaml que no están en la lista: los añade y los recuerda."""
    if not cfg.get("discover_repos") or not shutil.which("gh") or not cfg["repos"]:
        return []
    found = []
    for owner in sorted({r.split("/")[0] for r in cfg["repos"]}):
        p = run(["gh", "repo", "list", owner, "--limit", "500", "--no-archived", "--json", "nameWithOwner"],
                check=False, timeout=120)
        if p.returncode != 0:
            log(f"No he podido listar los repos de {owner}: {(p.stderr or p.stdout).strip()[-300:]}")
            continue
        for r in json.loads(p.stdout or "[]"):
            name = r.get("nameWithOwner")
            if not name or name in cfg["repos"] or name in (cfg.get("ignore_repos") or []):
                continue
            if time.time() - DISCOVERY["negative"].get(name, 0) < 6 * 3600:   # sin tablero: no lo miro cada vez
                continue
            q = run(["gh", "api", f"repos/{name}/contents/{BOARD}", "--silent"], check=False, timeout=60)
            if q.returncode == 0:
                found.append(name)
            else:
                DISCOVERY["negative"][name] = time.time()
    if found:
        cfg["repos"].extend(found)
        known = load_discovered()
        try:
            with open(DISCOVERED_PATH, "w", encoding="utf-8") as f:
                json.dump(sorted(set(known + found)), f, ensure_ascii=False, indent=1)
        except OSError as e:
            log(f"No he podido guardar los repos descubiertos: {e}")
        log(f"Repos nuevos con tablero: {', '.join(found)}; los añado.")
    return found


def pick_model(cfg, *wanted):
    """Primer modelo de `wanted` que esté en la lista de permitidos («haiku», «sonnet», «opus», «opusplan»…)."""
    allowed = [str(m).lower() for m in cfg["models"]["allowed"]]
    return next((m for m in (str(w or "").strip().lower() for w in wanted) if m in allowed), None)


def project_model(d, base):
    """`model` del .claude/settings.json del proyecto en su rama base, o None."""
    try:
        data = json.loads(subprocess.run(["git", "show", f"origin/{base}:.claude/settings.json"], cwd=d,
                                         capture_output=True, encoding="utf-8", timeout=60).stdout)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return None
    return data.get("model") if isinstance(data, dict) else None


def secrets_env():
    env = dict(os.environ)
    try:
        with open(SECRETS_PATH, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip().removeprefix("export ").strip()] = v.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return env


def claude_env(cfg):
    """Entorno para Claude: los secretos que necesita (CLAUDE_CODE_OAUTH_TOKEN…) pero sin acceso a GitHub.
    gh ve una configuración vacía (sin sesión) y git no tiene ayudante de credenciales ni puede preguntar, así
    que Claude puede hacer commits en local pero no push, ni borrar ramas o repos. Es un cinturón, no una jaula:
    Claude corre con tu usuario; el muro de verdad es el token limitado y la protección de ramas (README)."""
    env = secrets_env()
    # Claude Code copia los alias de tu bash (Omakub pone ls=eza…): un alias raro puede colgar una orden y con ella
    # toda la tarea. Este fichero, que Claude carga antes de cada orden, los quita.
    shell_file = os.path.join(cfg["workdir"], "claude-shell.sh")
    with open(shell_file, "w", encoding="utf-8") as f:
        f.write("# Lo genera el agente del tablero: Claude trabaja sin los alias de tu shell.\nunalias -a 2>/dev/null || true\n")
    env.setdefault("CLAUDE_ENV_FILE", shell_file)
    if cfg.get("claude_github"):
        return env
    for k in GITHUB_SECRETS + ("NTFY_TOKEN",):
        env.pop(k, None)
    empty = os.path.join(cfg["workdir"], ".sin-credenciales")
    os.makedirs(os.path.join(empty, "gh"), exist_ok=True)
    extra = {"credential.helper": "", "credential.https://github.com.helper": "", "core.sshCommand": "false",
             "url.https://github.com/.insteadOf": "git@github.com:"}
    n = int(env.get("GIT_CONFIG_COUNT") or 0)
    for i, (k, v) in enumerate(extra.items(), n):
        env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"] = k, v
    env.update({"GIT_CONFIG_COUNT": str(n + len(extra)), "GIT_TERMINAL_PROMPT": "0",
                "GH_CONFIG_DIR": os.path.join(empty, "gh"), "GH_PROMPT_DISABLED": "1"})
    return env


def run(args, cwd=None, check=True, timeout=600, input=None, env=None):
    p = subprocess.run(args, cwd=cwd, text=True, capture_output=True, timeout=timeout, input=input, env=env)
    if check and p.returncode != 0:
        out = (p.stderr or p.stdout or "").strip()[-800:]
        raise RuntimeError(f"«{' '.join(args[:3])}» falló ({p.returncode}): {out}")
    return p


def git(cwd, *args, check=True, timeout=600):
    return run(["git", *args], cwd=cwd, check=check, timeout=timeout)


# ---------------------------------------------------------------------------
# tasks.yaml como texto: se tocan solo las líneas de los campos que cambian,
# igual que hace el tablero, para no perder comentarios ni formato.
# ---------------------------------------------------------------------------
def unquote(v):
    v = v.strip()
    if v.startswith('"'):
        # Lee la cadena entre comillas hasta su cierre real: un « #» dentro del texto no es un comentario.
        try:
            return json.JSONDecoder().raw_decode(v)[0]
        except ValueError:
            return v[1:-1]
    if v.startswith("'"):
        return v[1:v.rfind("'")].replace("''", "'")
    return re.sub(r"\s+#.*$", "", v)


def indent(line):
    return len(line) - len(line.lstrip())


def task_blocks(lines):
    ti = next((i for i, l in enumerate(lines) if re.match(r"^tasks:", l)), -1)
    if ti < 0:
        return []
    starts, item_indent = [], None
    for j in range(ti + 1, len(lines)):
        if re.match(r"^[^\s#-]", lines[j]):
            break
        m = re.match(r"^(\s*)- id:(.*)$", lines[j])
        if m and (item_indent is None or len(m.group(1)) == item_indent):
            item_indent = len(m.group(1))
            starts.append((j, unquote(m.group(2))))
    blocks = []
    for j, tid in starts:
        end = len(lines)
        for k in range(j + 1, len(lines)):
            if lines[k].strip() and not lines[k].lstrip().startswith("#") and indent(lines[k]) <= item_indent:
                end = k
                break
        while end - 1 > j and not lines[end - 1].strip():
            end -= 1
        blocks.append({"id": tid, "start": j, "end": end, "F": item_indent + 2})
    return blocks


def get_field(lines, blk, key):
    pat = re.compile(r"^ {%d}%s:(.*)$" % (blk["F"], re.escape(key)))
    for j in range(blk["start"] + 1, blk["end"]):
        m = pat.match(lines[j])
        if m:
            return unquote(m.group(1))
    return None


YAML_RESERVED = {"true", "false", "yes", "no", "on", "off", "y", "n", "null", "~"}


def yaml_value(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return repr(v)   # números (coste, tokens) sin comillas
    v = str(v)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        return v
    plain = re.fullmatch(r"[A-Za-z_][\w./:-]*", v) and v.lower() not in YAML_RESERVED and not v.startswith("http")
    return v if plain else json.dumps(v, ensure_ascii=False)


def render_items(items, F):
    """Líneas YAML de una lista de subtareas (sin la cabecera), con sangría de campo F."""
    out = []
    for it in items:
        pairs = [(k, v) for k, v in it.items() if v not in (None, "", [])]
        for n, (k, v) in enumerate(pairs):
            val = json.dumps(v, ensure_ascii=False) if isinstance(v, list) else yaml_value(v)
            out.append(" " * (F + 2) + ("- " if n == 0 else "  ") + f"{k}: {val}")
    return out


def parse_subtasks(lines, blk):
    """Subtareas de una tarea leídas como texto. None si tienen un formato que no sé reescribir sin perder nada."""
    F = blk["F"]
    pat = re.compile(r"^ {%d}subtasks:\s*(\[\s*\])?\s*$" % F)
    at = next((j for j in range(blk["start"] + 1, blk["end"]) if pat.match(lines[j])), -1)
    if at < 0:
        return []
    items = []
    for j in range(at + 1, blk["end"]):
        line = lines[j]
        if not line.strip():
            continue
        if indent(line) <= F:
            break
        m = re.match(r"^ {%d}- (\w+):(.*)$" % (F + 2), line)
        if m:
            items.append({})
        else:
            m = re.match(r"^ {%d}(\w+):(.*)$" % (F + 4), line)
            if not m or not items:
                return None
        key, val = m.group(1), m.group(2).strip()
        if val in ("|", ">", "|-", ">-", "|+", ">+"):
            return None
        if val.startswith("["):
            try:
                items[-1][key] = json.loads(val)
                continue
            except ValueError:
                return None
        items[-1][key] = unquote(val)
    return items


def set_fields(text, tid, changes):
    eol = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(eol) if eol == "\r\n" else text.split("\n")
    trailing = bool(lines) and lines[-1] == ""
    if trailing:
        lines.pop()
    blk = next((b for b in task_blocks(lines) if b["id"] == tid), None)
    if not blk:
        raise RuntimeError(f"No encuentro la tarea {tid} en {BOARD}.")
    F, start, end = blk["F"], blk["start"], blk["end"]
    for key, val in changes.items():
        pat = re.compile(r"^ {%d}%s:" % (F, re.escape(key)))
        at = next((j for j in range(start + 1, end) if pat.match(lines[j])), -1)
        append = isinstance(val, tuple) and val[0] == "append"   # ("append", [items]): añadir a la lista
        if append and at >= 0 and not re.search(r"\[\s*\]\s*$", lines[at]):
            k = at + 1
            while k < end and (not lines[k].strip() or indent(lines[k]) > F):
                k += 1
            while k > at + 1 and not lines[k - 1].strip():
                k -= 1
            new = render_items(val[1], F)
            lines[k:k] = new
            end += len(new)
            continue
        if append:
            val = val[1]
        if isinstance(val, list):
            new = [" " * F + f"{key}:"] + render_items(val, F) if val else []
        else:
            new = [] if val is None else [" " * F + f"{key}: {yaml_value(val)}"]
        if at >= 0:
            k = at + 1
            while k < end and (not lines[k].strip() or indent(lines[k]) > F):
                k += 1
            while k > at + 1 and not lines[k - 1].strip():
                k -= 1
            lines[at:k] = new
            end += len(new) - (k - at)
        elif new:
            sub = re.compile(r"^ {%d}subtasks:" % F)
            pos = next((j for j in range(start + 1, end) if sub.match(lines[j])), end)
            lines[pos:pos] = new
            end += len(new)
    ti = next((i for i, l in enumerate(lines) if re.match(r"^tasks:", l)), len(lines))
    for i in range(ti):
        if re.match(r"^updated:", lines[i]):
            lines[i] = f"updated: {today()}"
    out = eol.join(lines) + (eol if trailing else "")
    # comprobación: la tarea sigue ahí con los valores nuevos (y con PyYAML, si está, que el YAML es válido)
    check_lines = out.split(eol) if eol == "\r\n" else out.split("\n")
    nb = next((b for b in task_blocks(check_lines) if b["id"] == tid), None)
    scalars = {k: v for k, v in changes.items() if not isinstance(v, (list, tuple))}
    if not nb or any(get_field(check_lines, nb, k) != (None if v is None else str(v)) for k, v in scalars.items()):
        raise RuntimeError(f"No he sabido actualizar {tid} en {BOARD} sin estropearlo.")
    if isinstance(changes.get("subtasks"), list):
        got = parse_subtasks(check_lines, nb)
        if got is None or [x.get("title") for x in got] != [x.get("title") for x in changes["subtasks"]]:
            raise RuntimeError(f"No he sabido escribir las subtareas de {tid} sin estropearlas.")
    try:
        import yaml  # opcional
        if len(yaml.safe_load(out)["tasks"]) != len(yaml.safe_load(text)["tasks"]):
            raise RuntimeError(f"Al actualizar {tid} ha cambiado el número de tareas.")
    except ImportError:
        pass
    return out


# ---------------------------------------------------------------------------
# Repos
# ---------------------------------------------------------------------------
def repo_dir(cfg, repo):
    return os.path.join(cfg["workdir"], "repos", repo.replace("/", "__"))


def ensure_links(cfg):
    """Enlaces simbólicos a carpetas locales junto a las copias de los repos (ver «links» en la configuración):
    así una ruta relativa como «../rpg-books» funciona igual que en tu carpeta de siempre, sin copiar nada."""
    base = os.path.join(cfg["workdir"], "repos")
    os.makedirs(base, exist_ok=True)
    for name, target in (cfg.get("links") or {}).items():
        link, target = os.path.join(base, name), os.path.expanduser(target)
        if not os.path.isdir(target):
            log(f"Enlace «{name}»: no existe {target}")
        elif os.path.islink(link) and os.path.realpath(link) == os.path.realpath(target):
            continue
        elif os.path.lexists(link) and not os.path.islink(link):
            log(f"Enlace «{name}»: ya hay una carpeta de verdad en {link}; no la toco")
        else:
            if os.path.islink(link):
                os.remove(link)
            os.symlink(target, link)
            log(f"Enlace «{name}» → {target}")


def ensure_clone(cfg, repo):
    d = repo_dir(cfg, repo)
    if not os.path.isdir(os.path.join(d, ".git")):
        os.makedirs(os.path.dirname(d), exist_ok=True)
        log(f"Clonando {repo}…")
        run(["git", "clone", "-q", cfg["clone_url"].format(repo=repo), d], timeout=1800)
        git(d, "remote", "set-head", "origin", "-a")
    if not git(d, "config", "user.email", check=False).stdout.strip():
        git(d, "config", "user.name", "Agente del tablero")
        git(d, "config", "user.email", "agente-tablero@users.noreply.github.com")
    return d


def default_branch(d):
    ref = git(d, "rev-parse", "--abbrev-ref", "origin/HEAD", check=False).stdout.strip()
    if not ref or ref == "origin/HEAD":
        git(d, "remote", "set-head", "origin", "-a")
        ref = git(d, "rev-parse", "--abbrev-ref", "origin/HEAD").stdout.strip()
    return ref.split("/", 1)[1]


def read_board(d, branch):
    p = git(d, "show", f"origin/{branch}:{BOARD}", check=False)
    return p.stdout if p.returncode == 0 else None


def board_worktree(d):
    """Carpeta aparte (git worktree) para editar el tablero sin tocar la carpeta donde trabaja Claude."""
    wt = d + "__tablero"
    if not os.path.isdir(os.path.join(wt, ".git")) and not os.path.isfile(os.path.join(wt, ".git")):
        git(d, "worktree", "prune")
        git(d, "worktree", "add", "-q", "-f", "--detach", wt)
    return wt


def commit_board(d, branch, tid, changes, message):
    """Aplica cambios a una tarea en la rama por defecto y hace push, reintentando si alguien empujó a la vez.
    Trabaja en un worktree aparte y sin rama (HEAD suelto): la carpeta de Claude sigue en su rama de trabajo."""
    wt = board_worktree(d)
    for attempt in range(5):
        git(wt, "fetch", "-q", "origin")
        git(wt, "checkout", "-q", "-f", "--detach", f"origin/{branch}")
        path = os.path.join(wt, BOARD)
        with open(path, encoding="utf-8", newline="") as f:
            text = f.read()
        ch = changes(text) if callable(changes) else changes
        if not ch:
            return
        if "agent_session" in ch:   # de quién es la conversación (Claude o Codex)
            ch = {**ch, "agent_engine": (getattr(CURRENT, "engine", None) or "claude") if ch["agent_session"] else None}
        out = set_fields(text, tid, ch)
        if out == text:
            return
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(out)
        git(wt, "add", BOARD)
        git(wt, "commit", "-q", "-m", message)
        p = git(wt, "push", "-q", "origin", f"HEAD:refs/heads/{branch}", check=False)
        if p.returncode == 0:
            return
        err = (p.stderr or p.stdout or "").strip()
        if not re.search(r"rejected|fetch first|non-fast-forward", err):
            raise RuntimeError(f"No puedo hacer push a GitHub: {err[-400:]}")
        log(f"El push del tablero se rechazó (cambio a la vez); reintento {attempt + 1}…")
        time.sleep(3)
    raise RuntimeError("No he podido subir el cambio del tablero tras varios intentos.")


def slug(s):
    s = s.lower()
    for a, b in zip("áéíóúüñ", "aeiouun"):
        s = s.replace(a, b)
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:40].strip("-") or "tarea"


# ---------------------------------------------------------------------------
# Una tarea
# ---------------------------------------------------------------------------
# Lo único que el agente añade a tu petición. Cómo se hace la tarea lo decide el proyecto (su CLAUDE.md, skills, hooks…).
REQUEST = """Te pido esto (tarea {tid} del tablero):

```yaml
{block}
```"""

AWAY = """

---
(Del tablero: no estoy delante mientras trabajas. Si necesitas preguntarme algo, acaba tu mensaje con la pregunta y te
contesto en esta misma conversación."""

WORK = """ Estás en la rama {branch}, que sale de {base}: haz commits en ella, pero no cambies de rama, ni hagas push, ni abras pull
requests, ni edites .board/, aunque lo digan el CLAUDE.md o las skills: de eso se encarga el tablero, y la rama se fusiona cuando yo dé
el visto bueno. Si hay que cambiar otro repo con copia en ../<dueño>__<repo>, hazlo en un worktree de esa copia y en una
rama que también se llame {branch}.)"""

PLAN = """ Por ahora quiero solo el plan: estás en modo plan, no cambies nada. Analiza la petición como se haga en este proyecto y
acaba con el plan entero escrito en tu mensaje, no en un fichero. Cuando lo apruebe, te diré que sigas.

Si el trabajo se puede partir en varios pasos que se puedan hacer y comprobar por separado, termina el mensaje con las
subtareas (de 2 a 6) en un bloque como este, una por línea:

```subtareas
- Título corto | qué hacer y cómo comprobarlo
```

Cada una la hará otro Claude en una conversación nueva, que NO verá este plan: solo la tarea, esta lista, lo que yo haya
contestado y los commits anteriores. Haz que cada línea sea autosuficiente: qué cambiar, dónde y cómo se comprueba. La
última subtarea ha de ser «Comprobar la tarea entera»: la prueba de punta a punta de lo que pide la petición, con lo
que dicte el CLAUDE.md del proyecto. Si es un cambio pequeño, no pongas el bloque.)"""

STEP = """

Esta tarea tiene un plan aprobado, dividido en subtareas. Haz SOLO la subtarea {n} de {total}: «{title}».{detail}
Las anteriores ya están hechas y guardadas en la rama (míralas con `git log --stat origin/{base}..HEAD` si lo necesitas).
No adelantes las siguientes.{last}{said}

Antes de acabar, comprueba tu cambio como diga el CLAUDE.md del proyecto y haz un commit (título «{tid} ({n}/{total}):
…», salvo que el proyecto pida otro formato). Cuando la subtarea esté acabada y comprobada, termina tu mensaje con una
línea que diga exactamente {done}. Si no puedes acabarla o tienes que preguntarme algo, no la pongas."""
STEP_LAST = """
Es la última: antes de poner {done}, comprueba la tarea entera (`git diff origin/{base}...HEAD`) contra lo que pide,
como diga el CLAUDE.md del proyecto, incluida la prueba de punta a punta si la hay; si no puedes, explica por qué y no
pongas la marca."""
STEP_DONE = "SUBTAREA HECHA"

HANDOFF = """

---
Traspaso: esta tarea ya la había empezado {prev}, que se ha quedado sin cuota, y no tienes su conversación: empiezas
de cero con lo que dejó. Lo que hay hecho está en la rama (commits) y en los informes; no repitas lo ya hecho.

Informes anteriores (agent_notes):
{notes}

Commits de la rama sobre {base}:
{log}
"""
GO = "Adelante: ya puedes hacer cambios."
CONTINUE = "Sigue donde lo dejaste."
MERGE = """He dado el visto bueno, pero la rama no se puede fusionar: {why}
Pon esta rama al día con origin/{base} (`git merge origin/{base}`), resuelve los conflictos respetando lo que hacen los
dos lados y comprueba que todo funciona. Cuando acabes se fusiona sola. Si no tienes claro con qué quedarte, deshaz con
`git merge --abort` y pregúntame."""

# Con `review: true` en la tarea (casilla del tablero), al acabar un turno con cambios los mira `models.review` en una
# conversación nueva. Una sola pasada y sin arreglar nada: lo que vea va al informe y decide el usuario.
REVIEW = """Eres quien REVISA, sin supervisión, un trabajo que ha hecho otro en el repo {repo}, rama {branch} (sale de {base}).
Se pidió la tarea {tid} del tablero:

```yaml
{block}
```

Comprueba que lo pedido está hecho y funciona de verdad. No te fíes de los mensajes de commit ni de los comentarios.
- Mira los cambios: `git diff origin/{base}...HEAD` (y, si existe, la copia de otro repo en `../*__{tid}`).
- Lee en el CLAUDE.md y los docs cómo se prueba este proyecto y pasa lo que toque a estos cambios. Si un test falla,
  mira si ya fallaba en origin/{base} antes de achacárselo a estos cambios.
- NO arregles nada, no edites archivos del repo, no hagas commits ni cambies de rama: lo que cambies se descarta.
- NO toques nada real: ni escribir en bases de datos o servicios de producción, ni migraciones, ni correos, ni
  despliegues. Si algo solo se puede probar así, dilo como no comprobado.
- Es un problema lo que esté mal, falte o rompa algo. Los gustos de estilo y lo que no se pidió, no.

Responde en castellano sencillo, breve y sin títulos: primero «Sin problemas» o «Hay problemas», después cada problema
(qué falla, dónde y cómo se reproduce), qué has comprobado y qué no has podido comprobar."""
REVIEW_MAX = 4000


def archive_done(text, archived, limit):
    """Pasa a `archived` (texto de hecho.yaml, o "") las tareas hechas sin tocar desde `limit` (AAAA-MM-DD) o antes.
    Se quedan las que el agente tiene a medias y aquellas de las que sale una tarea sin terminar (`related`).
    Devuelve (tasks.yaml, hecho.yaml, ids movidos)."""
    eol = "\r\n" if "\r\n" in text else "\n"
    lines = text.replace("\r\n", "\n").split("\n")
    blocks = task_blocks(lines)
    old = archived.replace("\r\n", "\n").rstrip("\n").split("\n") if archived.strip() else [
        "# Tareas hechas hace días (las archiva el agente del tablero). Las vivas están en tasks.yaml.", "tasks:"]
    known = {b["id"] for b in task_blocks(old)}
    is_done = lambda b: (get_field(lines, b, "status") or "").lower() == "hecho"
    parents = {get_field(lines, b, "related") for b in blocks if not is_done(b)}
    ids = [b["id"] for b in blocks]
    moved = [b for b in blocks if is_done(b) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", get_field(lines, b, "updated") or "")
             and get_field(lines, b, "updated") <= limit and b["id"] not in known and ids.count(b["id"]) == 1
             and b["id"] not in parents
             and (get_field(lines, b, "agent") or "").lower() not in ("cola", "trabajando", "esperando")]
    if not moved:
        return text, archived, []
    for b in moved:
        old += [("  " + l[b["F"] - 2:]) if l.strip() else "" for l in lines[b["start"]:b["end"]]]
    for b in reversed(moved):
        del lines[b["start"]:b["end"]]
    if len(moved) == len(blocks):
        lines = ["tasks: []" if re.match(r"^tasks:", l) else l for l in lines]
    gone = [b["id"] for b in moved]
    if [b["id"] for b in task_blocks(lines)] != [x for x in ids if x not in gone] or \
            [b["id"] for b in task_blocks(old)][-len(gone):] != gone:
        raise RuntimeError("No he sabido archivar las tareas hechas sin estropear el tablero.")
    return eol.join(lines), "\n".join(old) + "\n", gone


def archive_boards(cfg):
    """Archiva las tareas hechas de cada repo (commit y push a la rama por defecto). Solo sin tareas en marcha."""
    days = int(cfg.get("archive_days") or 0)
    if days <= 0:
        return
    limit = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
    for repo in cfg["repos"]:
        try:
            d = ensure_clone(cfg, repo)
            branch, wt = default_branch(d), board_worktree(d)
            for attempt in range(3):
                git(wt, "fetch", "-q", "origin")
                git(wt, "checkout", "-q", "-f", "--detach", f"origin/{branch}")
                path, arch = os.path.join(wt, BOARD), os.path.join(wt, ARCHIVE)
                if not os.path.exists(path):
                    break
                text = open(path, encoding="utf-8", newline="").read()
                before = open(arch, encoding="utf-8", newline="").read() if os.path.exists(arch) else ""
                out, after, ids = archive_done(text, before, limit)
                if not ids:
                    break
                for name, content in ((path, out), (arch, after)):
                    with open(name, "w", encoding="utf-8", newline="") as f:
                        f.write(content)
                git(wt, "add", BOARD, ARCHIVE)
                git(wt, "commit", "-q", "-m", f"Agente: {len(ids)} tarea(s) hecha(s) al archivo")
                if git(wt, "push", "-q", "origin", f"HEAD:refs/heads/{branch}", check=False).returncode == 0:
                    log(f"{repo}: {len(ids)} tarea(s) hecha(s) archivadas")
                    break
                time.sleep(3)
        except Exception as e:
            log(f"{repo}: no he podido archivar las tareas hechas: {e}")


def task_in(text, tid):
    lines = text.replace("\r\n", "\n").split("\n")
    blk = next((b for b in task_blocks(lines) if b["id"] == tid), None)
    if not blk:
        raise RuntimeError(f"La tarea {tid} ya no está en {BOARD}.")
    return lines, blk


def current_block(d, default, tid):
    git(d, "fetch", "-q", "origin")
    lines, blk = task_in(read_board(d, default) or "", tid)
    return for_claude("\n".join(l[blk["F"] - 2:] for l in lines[blk["start"]:blk["end"]]))


# Campos de la tarea que son del tablero y del agente, no de la petición: Claude no los ve (como en VS Code, donde
# solo le llega lo que pides). Los informes anteriores (agent_notes) ya están en su conversación si la retoma.
INTERNAL_FIELDS = ("agent", "agent_notes", "agent_session", "agent_branch", "agent_cost", "agent_tokens", "agent_model", "agent_engine",
                   "agent_subtasks", "agent_stop", "agent_request", "agent_wait", "pr", "pr_otros", "model", "review", "updated", "status")


def for_claude(block):
    """La tarea (texto YAML sin sangría, «- id:» en la columna 0) sin los campos internos ni sus líneas de
    continuación."""
    out, skip = [], False
    for line in block.split("\n"):
        m = re.match(r"^(?:- |  )(\w+):", line)
        if m and (line.startswith("- ") or len(line) - len(line.lstrip(" ")) == 2):
            skip = m.group(1) in INTERNAL_FIELDS
        if not skip:
            out.append(line)
    return "\n".join(out)


def open_vscode(cfg, d):
    if not cfg.get("open_vscode"):
        return
    try:
        subprocess.Popen([cfg["code"], "--new-window", d], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError as e:
        log(f"No he podido abrir VS Code: {e}")


def count_tokens(data):
    """Tokens de una ejecución de Claude (todos los modelos, subagentes incluidos): (total, salida, leídos de caché)."""
    mu = data.get("modelUsage")
    if isinstance(mu, dict) and mu:
        rows = [r for r in mu.values() if isinstance(r, dict)]
        keys = ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens", "outputTokens",
                "cacheReadInputTokens")
    else:
        rows = [data.get("usage") or {}]
        keys = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens",
                "output_tokens", "cache_read_input_tokens")
    n = lambda k: sum(int(r.get(k) or 0) for r in rows)
    return sum(n(k) for k in keys[:4]), n(keys[4]), n(keys[5])


def rate_limits(events):
    """Último uso de la suscripción que informa Claude Code: {"five_hour": {...}, "seven_day": {...}} o None."""
    limits = None
    for e in events:
        if e.get("type") != "rate_limit_event":
            continue
        info = e.get("rate_limit_info") or {}
        if isinstance(info.get("unifiedWindows"), dict):
            limits = info["unifiedWindows"]
        elif info.get("rateLimitType") and info.get("utilization") is not None:
            limits = {**(limits or {}), info["rateLimitType"]: info}
    return limits


LIMIT_TEXT = re.compile(r"hit your (?:usage )?limit|usage limit reached|limit reached", re.I)


def limit_info(events, data, text):
    """¿Se ha acabado la cuota de la suscripción? Devuelve (agotada, resets_at ISO o None): lo dice un
    rate_limit_event con estado «rejected» o el texto «You've hit your limit» del resultado."""
    resets, rejected = None, False
    for e in events:
        info = e.get("rate_limit_info") if e.get("type") == "rate_limit_event" else None
        if not isinstance(info, dict):
            continue
        if str(info.get("status") or "").lower() == "rejected":
            rejected = True
            resets = info.get("resetsAt") or resets
        elif str(info.get("status") or "").lower() == "allowed":
            rejected, resets = False, None   # un aviso posterior dice que ya hay cuota
    said = bool(data.get("is_error")) and bool(LIMIT_TEXT.search(text))
    if not (rejected and data.get("is_error")) and not said:
        return False, None
    if resets is None:
        for e in events:
            info = e.get("rate_limit_info") if e.get("type") == "rate_limit_event" else None
            if isinstance(info, dict) and info.get("resetsAt") and str(info.get("status") or "").lower() == "rejected":
                resets = info["resetsAt"]
    try:
        n = float(resets)
        n = n / 1000 if n > 1e11 else n   # segundos o milisegundos desde 1970
        return True, datetime.datetime.fromtimestamp(n).astimezone().isoformat(timespec="seconds")
    except (TypeError, ValueError):
        return True, None


def still_waiting(until):
    """¿Falta aún para la hora (ISO) en que se renueva la cuota?"""
    try:
        t = datetime.datetime.fromisoformat(str(until))
    except (TypeError, ValueError):
        return False
    if t.tzinfo is None:
        t = t.astimezone()
    return t > datetime.datetime.now().astimezone()


class ClaudeRun:
    def __init__(self, stdout, stderr, returncode, timed_out=False, lingered=False, stopped=False):
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode
        self.timed_out, self.lingered, self.stopped = timed_out, lingered, stopped


def kill_group(proc):
    """Cierra Claude y todo lo que lanzó (órdenes colgadas, servidores…): van en su propio grupo de procesos."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(10)
    except (ProcessLookupError, PermissionError):
        pass
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    except AttributeError:   # sin grupos de procesos (Windows, solo en pruebas)
        proc.kill()


def run_until_result(args, cwd, timeout, env, grace=60, on_event=None, should_stop=None, stop_every=60):
    """Como subprocess.run, pero si Claude ya dio su resultado y el proceso no se cierra (se queda esperando a
    algo que dejó en segundo plano, como una orden colgada), lo cierra al minuto en vez de esperar al tiempo máximo."""
    proc = subprocess.Popen(args, cwd=cwd, env=env, text=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, start_new_session=True)
    out, err = [], []
    # Hora del último «result» sin trabajo después. Claude puede cerrar varios turnos en una ejecución (p. ej. al
    # retomar contesta primero a un aviso que quedó en cola y luego sigue con la petición): si tras un resultado
    # vuelve a trabajar, no ha acabado.
    result = {"at": None}

    def read_out():
        for line in proc.stdout:
            out.append(line)
            if not line.startswith("{"):
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict):
                continue
            if e.get("type") == "result":
                result["at"] = time.time()
                continue
            if e.get("type") in ("assistant", "user"):
                result["at"] = None
            if on_event:
                try:
                    on_event(e)
                except Exception:
                    pass
    readers = [threading.Thread(target=read_out, daemon=True),
               threading.Thread(target=lambda: err.append(proc.stderr.read()), daemon=True)]
    for t in readers:
        t.start()
    deadline, timed_out, lingered, stopped = time.time() + timeout, False, False, False
    next_stop_check = time.time() + stop_every
    while proc.poll() is None:
        at = result["at"]
        if at and time.time() - at > grace:
            log("Claude ya terminó pero el proceso no se cierra (algo quedó colgado en segundo plano); lo cierro.")
            kill_group(proc)
            lingered = True
            break
        if time.time() > deadline:
            kill_group(proc)
            timed_out = True
            break
        if should_stop and time.time() > next_stop_check:
            next_stop_check = time.time() + stop_every
            try:
                stop = should_stop()
            except Exception:
                stop = False
            if stop:
                log("Me piden parar la tarea desde el tablero; cierro Claude.")
                kill_group(proc)
                stopped = True
                break
        time.sleep(1)
    for t in readers:
        t.join(15)
    return ClaudeRun("".join(out), "".join(err), proc.returncode, timed_out, lingered, stopped)


# ---------- estado en directo para el tablero ----------
CURRENT = threading.local()   # tarea del hilo actual: (repo, rama por defecto, id)
LIVE_LOG_MAX = 60
LIVE = {"lock": threading.Lock(), "tasks": {}, "limits": None, "pushed": 0.0, "dirty": False}


def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def live_start(repo, tid, title, phase):
    with LIVE["lock"]:
        LIVE["tasks"][(repo, tid)] = {"repo": repo, "id": tid, "title": title, "fase": phase, "inicio": now_iso(),
                                      "actividad_hora": now_iso(), "actividad": []}
        LIVE["dirty"] = True


def live_set(repo, tid, **kw):
    with LIVE["lock"]:
        t = LIVE["tasks"].get((repo, tid))
        if t:
            t.update(kw)
            LIVE["dirty"] = True


def live_end(repo, tid):
    with LIVE["lock"]:
        LIVE["tasks"].pop((repo, tid), None)
        LIVE["dirty"] = True


def describe_event(e):
    """Qué está haciendo Claude, en una línea, a partir de un evento de su salida stream-json."""
    if e.get("type") != "assistant":
        return []
    out = []
    for c in (e.get("message") or {}).get("content") or []:
        if not isinstance(c, dict):
            continue
        if c.get("type") == "tool_use":
            i, n = c.get("input") or {}, c.get("name") or "?"
            path = os.path.basename(str(i.get("file_path") or i.get("notebook_path") or ""))
            what = {"Read": f"Lee {path}", "Edit": f"Edita {path}", "MultiEdit": f"Edita {path}",
                    "Write": f"Escribe {path}", "NotebookEdit": f"Edita {path}",
                    "Grep": f"Busca «{i.get('pattern', '')}»", "Glob": f"Busca ficheros {i.get('pattern', '')}",
                    "TodoWrite": "Actualiza su lista de pasos", "WebFetch": f"Lee {i.get('url', '')}",
                    "WebSearch": f"Busca en internet «{i.get('query', '')}»"}.get(n)
            if not what:
                if n == "Bash":
                    what = i.get("description") or f"Ejecuta: {i.get('command', '')}"
                else:
                    what = f"{n}: {i.get('description') or i.get('prompt') or ''}"
            out.append(" ".join(str(what).split())[:140])
        elif c.get("type") == "text" and str(c.get("text") or "").strip():
            out.append("Escribe: " + " ".join(str(c["text"]).split())[:120])
    return out


def describe_results(e):
    """Resultados de herramientas (evento «user» con tool_result): marca los errores con ⚠ y enseña el final de la
    salida, para ver fallos de órdenes, descargas o tiempos de espera que de otro modo no se ven."""
    if e.get("type") != "user":
        return []
    content = (e.get("message") or {}).get("content")
    if not isinstance(content, list):
        return []
    out = []
    for c in content:
        if not isinstance(c, dict) or c.get("type") != "tool_result":
            continue
        body = c.get("content")
        if isinstance(body, list):
            body = " ".join(str(b.get("text", "")) for b in body if isinstance(b, dict))
        text = " ".join(str(body or "").split())
        if c.get("is_error"):
            out.append("⚠ Error: " + (text[-200:] or "sin mensaje"))
        elif re.search(r"\b(error|traceback|failed|fatal|timed? ?out|command not found|permission denied)\b", text[-400:], re.I):
            out.append("⚠ Salida con posible fallo: " + text[-160:])
    return out


def live_event(e, task=None):
    # Se llama desde el hilo que lee la salida de Claude, donde CURRENT (threading.local) está vacío: la tarea
    # tiene que venir como argumento.
    task = task or getattr(CURRENT, "task", None)
    if task and e.get("type") == "system" and e.get("session_id"):
        live_set(task[0], task[2], sesion=e["session_id"])
    lines = describe_event(e) + describe_results(e)
    if not task or not lines:
        return
    stamp = time.strftime("%H:%M")
    with LIVE["lock"]:
        t = LIVE["tasks"].get((task[0], task[2]))
        if t:
            t["actividad"] = (t["actividad"] + [f"{stamp} {x}" for x in lines])[-LIVE_LOG_MAX:]
            t["actividad_hora"] = now_iso()
            LIVE["dirty"] = True


CONV_MAX = 400          # entradas de la conversación que se publican (las más recientes)
CONV_TEXT_MAX = 2000    # caracteres por mensaje de Claude


def conv_file(repo, tid):
    return f"conversacion-{repo.replace('/', '-')}-{tid}.json"


def session_transcript(sid):
    """Registro de la sesión que guarda Claude Code (~/.claude/projects/<carpeta>/<sesión>.jsonl)."""
    if not sid or not re.fullmatch(r"[\w-]+", sid):
        return None
    hits = glob.glob(os.path.join(os.path.expanduser("~/.claude/projects"), "*", f"{sid}.jsonl"))
    return max(hits, key=os.path.getmtime) if hits else None


def conversation(sid):
    """La conversación de Claude en la tarea (lo que dice, lo que hace y los errores), leída de su registro: lo
    mismo que se ve en una sesión de VS Code, para enseñarlo en el tablero."""
    path = session_transcript(sid)
    if not path:
        return None
    out = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict) or d.get("type") not in ("assistant", "user") or d.get("isSidechain"):
                continue
            try:
                hora = datetime.datetime.fromisoformat(str(d.get("timestamp", "")).replace("Z", "+00:00")).astimezone().strftime("%d/%m %H:%M")
            except ValueError:
                hora = ""
            content = (d.get("message") or {}).get("content")
            if d["type"] == "user":
                if isinstance(content, str) and content.strip():   # lo que le manda el agente (petición, respuestas…)
                    out.append({"h": hora, "k": "agente", "s": content.strip()[:CONV_TEXT_MAX]})
                elif isinstance(content, list):
                    for line_ in describe_results({"type": "user", "message": {"content": content}}):
                        out.append({"h": hora, "k": "error", "s": line_})
                continue
            for c in content if isinstance(content, list) else []:
                if not isinstance(c, dict):
                    continue
                if c.get("type") == "text" and str(c.get("text") or "").strip():
                    out.append({"h": hora, "k": "claude", "s": str(c["text"]).strip()[:CONV_TEXT_MAX]})
                elif c.get("type") == "tool_use":
                    what = describe_event({"type": "assistant", "message": {"content": [c]}})
                    if what:
                        out.append({"h": hora, "k": "accion", "s": what[0]})
    return out[-CONV_MAX:]


def publish_live(cfg, force=False):
    """uso.json y estado.json en la rama «uso» del repo del tablero (un solo commit que se reescribe). Usa un repo
    git aparte (estado.git) para no tocar las copias en las que trabaja Claude."""
    repo = usage_repo(cfg)
    if not repo:
        return
    with LIVE["lock"]:
        if not force and (not LIVE["dirty"] or time.time() - LIVE["pushed"] < 30):
            return
        tareas = []
        for t in LIVE["tasks"].values():
            d = dict(t, actividad=list(t["actividad"]))
            try:   # latido: si Claude lleva un rato sin eventos (orden larga, descarga…), se dice qué estaba haciendo
                quiet = (datetime.datetime.now().astimezone() - datetime.datetime.fromisoformat(t["actividad_hora"])).total_seconds()
                if quiet >= 60 and t["actividad"]:
                    d["latido"] = f"Sigue en: {t['actividad'][-1][6:]} (sin novedades desde hace {int(quiet // 60)} min)"
            except ValueError:
                pass
            tareas.append(d)
        files = {"estado.json": {"updated": now_iso(), "version": VERSION["commit"], "tareas": tareas}}
        for d in tareas:
            if d.get("sesion"):
                d["conversacion"] = conv_file(d["repo"], d["id"])
        if LIVE["limits"] or LIVE.get("limits_codex") or LIVE.get("openai"):
            # Claude en las claves de siempre (index.html antiguo); Codex aparte en «codex»; la suscripción de
            # OpenAI (T-035) en «openai»
            uso = {"updated": LIVE.get("limits_at") or LIVE.get("limits_codex_at") or LIVE["openai"].get("updated"),
                   **(LIVE["limits"] or {})}
            if LIVE.get("limits_codex"):
                uso["codex"] = {"updated": LIVE["limits_codex_at"], **LIVE["limits_codex"]}
            if LIVE.get("openai"):
                uso["openai"] = LIVE["openai"]
            files["uso.json"] = uso
        LIVE["dirty"], LIVE["pushed"] = False, time.time()
    for d in tareas:
        if d.get("conversacion"):
            try:
                conv = conversation(d["sesion"])
            except OSError:
                conv = None
            if conv is not None:
                files[d["conversacion"]] = {"updated": now_iso(), "repo": d["repo"], "id": d["id"], "entradas": conv}
            else:
                d.pop("conversacion")
    try:
        g = os.path.join(cfg["workdir"], "estado.git")
        if not os.path.isdir(g):
            run(["git", "init", "-q", "--bare", g])
        entries = ""
        for name, data in sorted(files.items()):
            blob = run(["git", "--git-dir", g, "hash-object", "-w", "--stdin"],
                       input=json.dumps(data, ensure_ascii=False, indent=1) + "\n").stdout.strip()
            entries += f"100644 blob {blob}\t{name}\0"
        tree = run(["git", "--git-dir", g, "mktree", "-z"], input=entries).stdout.strip()
        commit = run(["git", "--git-dir", g, "-c", "user.name=Agente del tablero",
                      "-c", "user.email=agente-tablero@users.noreply.github.com", "commit-tree", tree,
                      "-m", "Estado del PC y uso de Claude (lo actualiza el agente)"]).stdout.strip()
        run(["git", "--git-dir", g, "push", "-q", "--force", cfg["clone_url"].format(repo=repo),
             f"{commit}:refs/heads/{cfg['usage_branch']}"], timeout=120)
    except Exception as e:
        with LIVE["lock"]:
            LIVE["dirty"] = True
        log(f"No he podido publicar el estado del PC: {e}")


VERSION = {"commit": None}   # último commit de agente/ con el que arrancó este programa


def live_publisher(cfg):
    """Hilo que sube el estado cada 30 s si cambió; y sin cambios, cada minuto con tareas o cada 5 sin ellas, para que
    el tablero sepa que el PC sigue encendido."""
    while True:
        time.sleep(10)
        with LIVE["lock"]:
            busy = bool(LIVE["tasks"])
            if time.time() - LIVE["pushed"] > (60 if busy else 300):
                LIVE["dirty"] = True
        publish_live(cfg)


def stop_requested(repo, branch, tid):
    """¿Han pulsado «Parar» en el tablero? (agent_stop en la tarea, leído de GitHub con la API)."""
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/contents/{BOARD}?ref={branch}",
                                 headers={"Accept": "application/vnd.github.raw+json",
                                          **({"Authorization": f"Bearer {token}"} if token else {})})
    text = urllib.request.urlopen(req, timeout=20).read().decode("utf-8")
    lines, blk = task_in(text, tid)
    return str(get_field(lines, blk, "agent_stop") or "").lower() in ("true", "yes", "si", "sí", "1")


STEPS_SEP = "\n::pasos::\n"
STEPS_MAX = 12000
REPORT_MAX = 16000


def narration(events, final):
    """Lo que Claude va contando entre herramienta y herramienta (sin código ni salidas de órdenes), para la
    sección «Paso a paso» de la charla. El último texto es el informe final y se omite."""
    out, stamp = [], time.strftime("%H:%M")
    texts = [c.get("text") for e in events if e.get("type") == "assistant"
             for c in (e.get("message") or {}).get("content") or [] if isinstance(c, dict) and c.get("type") == "text"]
    for t in texts:
        t = re.sub(r"```.*?```", " ", str(t or ""), flags=re.S)
        t = " ".join(t.split())
        if len(t) < 15 or t == final.strip() or t in final:
            continue
        out.append(f"{stamp} {t[:700]}")
    return out


def steps_block():
    """Texto «Paso a paso» acumulado en la tarea actual, listo para pegar al final de una entrada de la charla."""
    steps = getattr(CURRENT, "steps", None) or []
    keep, size = [], 0
    for x in reversed(steps):             # si no caben todos, los más recientes
        size += len(x) + 1
        if size > STEPS_MAX:
            break
        keep.append(x)
    return (STEPS_SEP + "\n".join(reversed(keep))) if keep else ""


def run_claude(cfg, d, prompt, session=None, model=None, plan=False):
    """Lanza Claude Code sin supervisión. Devuelve {ok, text, session, cost, tokens, out, cache, limits}.
    Con `plan`, en modo plan: solo lee (y con «opusplan» es cuando trabaja Opus)."""
    extra = list(cfg.get("claude_args", []))
    if plan:   # saltarse los permisos anularía el modo plan
        extra = [a for a in extra if a != "--dangerously-skip-permissions"] + ["--permission-mode", "plan"]
    args = [cfg["claude"], "-p", prompt, "--output-format", "stream-json", "--verbose", *extra]
    if model:
        args += ["--model", model]
    if session:
        args += ["--resume", session]
    task = getattr(CURRENT, "task", None)
    if task and session:
        live_set(task[0], task[2], sesion=session)

    p = run_until_result(args, d, int(cfg["timeout_minutes"]) * 60, claude_env(cfg),
                         on_event=lambda e: live_event(e, task),
                         should_stop=(lambda: stop_requested(*task)) if task else None)
    if p.timed_out:
        return {"ok": False, "text": f"Claude no terminó en {cfg['timeout_minutes']} minutos y lo he parado.",
                "session": session}
    events = []
    for line in (p.stdout or "").splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if isinstance(e, dict):
                events.append(e)
    data = next((e for e in reversed(events) if e.get("type") == "result"), None)
    if p.stopped:
        return {"ok": False, "stopped": True, "text": "La has parado desde el tablero.",
                "session": next((e["session_id"] for e in events if e.get("session_id")), session)}
    if data is None:
        err = (p.stderr or p.stdout or "").strip()[-1500:]
        return {"ok": False, "text": f"Claude terminó con código {p.returncode} y una salida que no entiendo:\n{err}",
                "session": session}
    tokens, out, cache = count_tokens(data)
    if getattr(CURRENT, "task", None):
        CURRENT.steps = (getattr(CURRENT, "steps", None) or []) + narration(events, str(data.get("result") or ""))
    limits = rate_limits(events)
    if limits:
        publish_usage(cfg, limits)
    text = str(data.get("result") or "").strip()
    if plan:   # si Claude entrega el plan con ExitPlanMode, su mensaje final puede no repetirlo
        plans = [c["input"]["plan"] for e in events if e.get("type") == "assistant"
                 for c in (e.get("message") or {}).get("content") or []
                 if isinstance(c, dict) and c.get("name") == "ExitPlanMode" and (c.get("input") or {}).get("plan")]
        if plans and plans[-1].strip() not in text:
            text = (plans[-1].strip() + "\n\n" + text).strip()
    errors = " ".join(str(x) for x in (data.get("errors") or []) if x).strip()
    limited, resets_at = limit_info(events, data, text or errors)
    if limited:   # cuota agotada: no es un fallo, quien llama espera a la renovación
        return {"ok": False, "limited": True, "resets_at": resets_at, "session": data.get("session_id") or session,
                "text": text or errors or "Claude ha llegado al límite de uso.",
                "cost": float(data.get("total_cost_usd") or 0), "tokens": tokens, "out": out, "cache": cache,
                "limits": limits}
    if not text and (errors or data.get("startup_failure_reason")):   # p. ej. --resume de una sesión que ya no está
        lost = data.get("startup_failure_reason") == "resume_target_not_found" or "no conversation found" in errors.lower()
        return {"ok": False, "lost_session": lost, "session": data.get("session_id") or session,
                "text": errors or f"Claude no pudo arrancar ({data.get('startup_failure_reason')}).",
                "cost": float(data.get("total_cost_usd") or 0), "tokens": tokens, "out": out, "cache": cache,
                "limits": limits}
    if text.rstrip(".").lower() in ("", "no response requested"):   # sin informe: no se da por acabada
        return {"ok": False, "text": "Claude terminó sin decir nada: puede que se cortara a mitad. Reintenta donde "
                "se quedó para que siga.", "session": data.get("session_id") or session,
                "cost": float(data.get("total_cost_usd") or 0), "tokens": tokens, "out": out, "cache": cache,
                "limits": limits}
    return {"ok": not data.get("is_error") and (p.returncode == 0 or p.lingered),
            "text": text,
            "session": data.get("session_id") or session,
            "cost": float(data.get("total_cost_usd") or 0), "tokens": tokens, "out": out, "cache": cache,
            "limits": limits}


def codex_bin(cfg):
    """Ruta de Codex: la de la config si está en el PATH; si no (el servicio no ve el PATH de mise), la última
    instalación de node de mise."""
    c = cfg.get("codex") or "codex"
    if shutil.which(c):
        return c
    found = sorted(glob.glob(os.path.expanduser("~/.local/share/mise/installs/node/*/bin/codex")))
    return found[-1] if found else c


def codex_model(cfg, model):
    """Modelo de Codex equivalente al de Claude `model`; «codex/xxx» es el modelo xxx tal cual; None = el suyo."""
    model = str(model or "")
    if model.startswith("codex/"):
        return model[6:] or None
    return ((cfg.get("models") or {}).get("codex") or {}).get(model) or None


def codex_limits(session):
    """Uso de la suscripción de Codex: el último `token_count` del fichero de sesión (--json no lo emite).
    {"five_hour": {...}, "seven_day": {...}} con utilization (0-1) y resetsAt (epoch), o None."""
    if not session:
        return None
    home = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
    files = glob.glob(os.path.join(home, "sessions", "*", "*", "*", f"rollout-*{session}.jsonl"))
    rl = None
    for f in files[:1]:
        try:
            with open(f, encoding="utf-8") as fh:
                for line in fh:
                    if '"token_count"' in line:
                        try:
                            x = (json.loads(line).get("payload") or {}).get("rate_limits")
                        except ValueError:
                            continue
                        rl = x or rl
        except OSError:
            pass
    if not isinstance(rl, dict):
        return None
    out = {}
    for src, dst in (("primary", "five_hour"), ("secondary", "seven_day")):
        w = rl.get(src)
        if isinstance(w, dict):
            pct = w.get("used_percent")   # mismo formato que Claude: utilization 0-1 y resetsAt (epoch)
            out[dst] = {"utilization": None if pct is None else float(pct) / 100, "resetsAt": w.get("resets_at"),
                        "window_minutes": w.get("window_minutes")}
    return out or None


def codex_usage(cfg):
    """Uso de la suscripción de Codex/OpenAI (T-035): el último `rate_limits` de un `token_count` del fichero de
    sesión más reciente de <codex_home>/sessions. Cada ventana se asigna por sus minutos (300 = 5 h, 10080 = semana).
    {"five_hour": {utilization 0-1, resetsAt}, "seven_day": {…}, "plan", "updated"} o None si no hay dato."""
    home = cfg.get("codex_home") or os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
    files = []
    for f in glob.glob(os.path.join(os.path.expanduser(home), "sessions", "**", "rollout-*.jsonl"), recursive=True):
        try:
            files.append((os.path.getmtime(f), f))
        except OSError:
            pass
    if not files:
        return None
    rl = None
    try:
        with open(max(files)[1], encoding="utf-8") as fh:
            for line in fh:
                if '"token_count"' in line and '"rate_limits"' in line:
                    try:
                        x = (json.loads(line).get("payload") or {}).get("rate_limits")
                    except (ValueError, AttributeError):
                        continue
                    if isinstance(x, dict):
                        rl = x
    except OSError:
        return None
    if not rl:
        return None
    out = {}
    for w in (rl.get("primary"), rl.get("secondary")):
        if not isinstance(w, dict):
            continue
        key = {300: "five_hour", 10080: "seven_day"}.get(w.get("window_minutes"))
        try:
            pct = float(w["used_percent"])
        except (KeyError, TypeError, ValueError):
            continue
        if key:
            out[key] = {"utilization": pct / 100, "resetsAt": w.get("resets_at")}
    if not out:
        return None
    out["plan"] = rl.get("plan_type")
    out["updated"] = now_iso()
    return out


CODEX_LIMIT_TEXT = re.compile(r"usage limit", re.I)
CODEX_RETRY_AT = re.compile(r"try again at (\d{1,2}):(\d{2})\s*([AP]M)?", re.I)


def codex_event_message(e):
    return str(e.get("message") or (e.get("error") or {}).get("message") or "")


def codex_limit_info(events, limits):
    """¿Se ha acabado la cuota de Codex? Lo dice un `error`/`turn.failed` con «You've hit your usage limit…».
    Devuelve (agotada, resets_at ISO o None): la hora sale del propio texto («try again at 3:42 PM») o, si no,
    de la ventana llena que informa el fichero de sesión."""
    msg = next((codex_event_message(e) for e in reversed(events) if e.get("type") in ("error", "turn.failed")
                and CODEX_LIMIT_TEXT.search(codex_event_message(e))), None)
    if msg is None:
        return False, None
    now = datetime.datetime.now().astimezone()
    m = CODEX_RETRY_AT.search(msg)
    if m:
        h, mi, ap = int(m.group(1)), int(m.group(2)), (m.group(3) or "").upper()
        if ap:
            h = h % 12 + (12 if ap == "PM" else 0)
        if h < 24 and mi < 60:
            t = now.replace(hour=h, minute=mi, second=0, microsecond=0)
            if t <= now:
                t += datetime.timedelta(days=1)
            return True, t.isoformat(timespec="seconds")
    ends = [w["resetsAt"] for w in (limits or {}).values()
            if isinstance(w, dict) and w.get("resetsAt") and (w.get("utilization") or 0) >= 1]
    if ends:
        return True, datetime.datetime.fromtimestamp(min(ends)).astimezone().isoformat(timespec="seconds")
    return True, None


def run_codex(cfg, d, prompt, session=None, model=None, plan=False):
    """Como run_claude, pero con Codex CLI (`codex exec --json` / `codex exec resume`). Mismo resultado:
    {ok, text, session, cost, tokens, out, cache, limits} (+ limited y resets_at si se acabó la cuota).
    Con `plan`, sandbox de solo lectura; si no, sin pedir permisos y con el sandbox de `codex_sandbox`.
    Codex no informa del coste en dinero (cost = 0)."""
    sandbox = "read-only" if plan else cfg.get("codex_sandbox") or "workspace-write"
    exe = codex_bin(cfg)
    args = [exe, *cfg.get("codex_args", []), "-c", 'approval_policy="never"']
    cm = codex_model(cfg, model)
    if session:   # `resume` no acepta -s ni -C: el sandbox va por configuración
        args += ["exec", "resume", "--json", "--skip-git-repo-check", "-c", f'sandbox_mode="{sandbox}"']
        args += (["-m", cm] if cm else []) + [session, prompt]
    else:
        args += ["exec", "--json", "--skip-git-repo-check", "-s", sandbox] + (["-m", cm] if cm else []) + [prompt]
    env = claude_env(cfg)
    if os.path.isabs(exe):
        env["PATH"] = os.path.dirname(exe) + os.pathsep + env.get("PATH", "")
    task = getattr(CURRENT, "task", None)
    if task and session:
        live_set(task[0], task[2], sesion=session)

    def on_event(e):
        if task and e.get("type") == "thread.started" and e.get("thread_id"):
            live_set(task[0], task[2], sesion=e["thread_id"])
    p = run_until_result(args, d, int(cfg["timeout_minutes"]) * 60, env, on_event=on_event,
                         should_stop=(lambda: stop_requested(*task)) if task else None)
    events = []
    for line in (p.stdout or "").splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if isinstance(e, dict):
                events.append(e)
    sid = next((e["thread_id"] for e in events if e.get("type") == "thread.started" and e.get("thread_id")), session)
    if p.timed_out:
        return {"ok": False, "text": f"Codex no terminó en {cfg['timeout_minutes']} minutos y lo he parado.",
                "session": sid}
    if p.stopped:
        return {"ok": False, "stopped": True, "text": "La has parado desde el tablero.", "session": sid}
    msgs = [e["item"] for e in events if e.get("type") == "item.completed"
            and (e.get("item") or {}).get("type") == "agent_message" and (e["item"].get("text") or "").strip()]
    final = [m for m in msgs if m.get("phase") == "final_answer"] or msgs
    text = str(final[-1]["text"]).strip() if final else ""
    done = [e.get("usage") or {} for e in events if e.get("type") == "turn.completed"]
    n = lambda k: sum(int(u.get(k) or 0) for u in done)
    tokens, out, cache = n("input_tokens") + n("output_tokens"), n("output_tokens"), n("cached_input_tokens")
    limits = codex_limits(sid)
    if limits:
        publish_usage(cfg, limits, "codex")
    base = {"session": sid, "cost": 0.0, "tokens": tokens, "out": out, "cache": cache, "limits": limits}
    limited, resets_at = codex_limit_info(events, limits)
    if limited:   # cuota agotada: no es un fallo, quien llama espera a la renovación
        return {**base, "ok": False, "limited": True, "resets_at": resets_at,
                "text": text or "Codex ha llegado al límite de uso."}
    if not done:
        err = next((codex_event_message(e) for e in reversed(events) if e.get("type") in ("error", "turn.failed")),
                   "") or (p.stderr or "").strip()[-1500:]
        lost = bool(session) and "no session" in err.lower()
        return {**base, "ok": False, "lost_session": lost,
                "text": f"Codex terminó con código {p.returncode} sin acabar el turno:\n{err}".strip()}
    if not text:
        return {**base, "ok": False, "text": "Codex terminó sin decir nada: puede que se cortara a mitad. Reintenta "
                "donde se quedó para que siga."}
    return {**base, "ok": p.returncode == 0 or p.lingered, "text": text}


ENGINE_NAMES = {"claude": "Claude", "codex": "Codex"}
QUOTA = {}   # herramienta -> hora ISO en que se le renueva la cuota (en memoria: al reiniciar se vuelve a probar)


def engines_of(cfg):
    """Herramientas activas, en orden de preferencia (siempre alguna: sin config, solo Claude)."""
    out = [e for e in (cfg.get("engines") or []) if e in ENGINE_NAMES]
    return list(dict.fromkeys(out)) or ["claude"]


def mark_limited(cfg, engine, until):
    """Anota que `engine` no tiene cuota hasta `until` (sin hora, se prueba de nuevo pasado un rato)."""
    if not until:
        until = (datetime.datetime.now().astimezone()
                 + datetime.timedelta(minutes=int(cfg.get("limit_retry_minutes") or 30))).isoformat(timespec="seconds")
    QUOTA[engine] = until
    return until


def quota_left(engine):
    return still_waiting(QUOTA.get(engine))


def earliest_renewal(engines):
    """La renovación más próxima de entre `engines` (hora ISO) o None."""
    ends = []
    for e in engines:
        try:
            t = datetime.datetime.fromisoformat(str(QUOTA.get(e)))
        except (TypeError, ValueError):
            continue
        ends.append(t if t.tzinfo else t.astimezone())
    return min(ends).isoformat(timespec="seconds") if ends else None


def engine_of_model(model):
    """La herramienta a la que pertenece un modelo fijado en la tarea («codex/xxx» es de Codex)."""
    return "codex" if str(model or "").strip().lower().startswith("codex/") else "claude"


def candidate_engines(cfg, current=None, fixed=None):
    """Herramientas posibles, por orden: la de la conversación (`current`) y luego las de `engines`. Un `model`
    fijado en la tarea manda y no se cambia de herramienta."""
    engines = engines_of(cfg)
    if fixed:
        forced = engine_of_model(fixed)
        return [forced if forced in engines else engines[0]]
    return ([current] + [e for e in engines if e != current]) if current in engines else engines


def pick_engine(cfg, current=None, fixed=None, tried=()):
    """La primera herramienta candidata con cuota que no se haya probado ya, o None."""
    return next((e for e in candidate_engines(cfg, current, fixed) if e not in tried and not quota_left(e)), None)


def handoff(d, default, tid, base, prev):
    """Lo que se le cuenta a la herramienta que releva a otra a mitad de tarea (no hay conversación que seguir)."""
    lines, blk = task_in(read_board(d, default) or "", tid)
    notes = (get_field(lines, blk, "agent_notes") or "").strip()[-6000:] or "(ninguno)"
    log_ = git(d, "log", "--oneline", "-n", "40", f"origin/{base}..HEAD", check=False).stdout.strip() or "(ninguno)"
    return HANDOFF.format(prev=prev, notes=notes, base=base, log=log_)


def run_engine(cfg, engine, d, prompt, session=None, model=None, plan=False):
    return (run_codex if engine == "codex" else run_claude)(cfg, d, prompt, session=session, model=model, plan=plan)


def run_fresh(cfg, d, prompt, model, plan=False):
    """Una conversación nueva con la primera herramienta que tenga cuota (revisiones). Si no queda ninguna,
    devuelve el último resultado, con limited."""
    tried, r = set(), {"ok": False, "text": "No queda cuota en ninguna herramienta.", "session": None, "cost": 0,
                       "tokens": 0, "out": 0, "cache": 0, "limits": None}
    while True:
        e = pick_engine(cfg, tried=tried)
        if not e:
            return r
        r = run_engine(cfg, e, d, prompt, model=model, plan=plan)
        if not r.get("limited"):
            return r
        mark_limited(cfg, e, r.get("resets_at"))
        tried.add(e)


USAGE_STATE = {"published": 0.0}


def usage_repo(cfg):
    return cfg.get("usage_repo") or next((r for r in cfg["repos"] if r.split("/")[-1] == "tablero"), None)


def publish_usage(cfg, limits, engine="claude"):
    """Deja el último uso de la suscripción en uso.json, en una rama aparte del repo del tablero con un solo commit
    (se reescribe cada vez: no llena el historial ni toca la rama principal)."""
    if not usage_repo(cfg) or not limits:
        return
    with LIVE["lock"]:
        mine = {k: limits[k] for k in ("five_hour", "seven_day") if isinstance(limits.get(k), dict)}
        if engine == "codex":
            LIVE["limits_codex"], LIVE["limits_codex_at"] = mine, now_iso()
        else:
            LIVE["limits"], LIVE["limits_at"] = mine, now_iso()
    publish_live(cfg, force=True)
    USAGE_STATE["published"] = time.time()


def refresh_usage(cfg):
    """Sin tareas, una consulta mínima a Haiku para que el tablero tenga el uso al día (cuenta también lo que
    uses tú a mano en otros equipos)."""
    USAGE_STATE["published"] = time.time()   # aunque falle, no reintento hasta la próxima vuelta
    d = os.path.join(cfg["workdir"], "uso")
    os.makedirs(d, exist_ok=True)
    r = run_claude(cfg, d, "Responde solo: ok", model="haiku")
    if not r.get("limits"):
        log("No he podido leer el uso de Claude: " + r["text"][:300])


def publish_openai_usage(cfg, limits):
    """Guarda el uso de la suscripción de OpenAI (Codex) y lo publica en uso.json bajo «openai»."""
    if not usage_repo(cfg) or not limits:
        return
    with LIVE["lock"]:
        LIVE["openai"] = limits
    publish_live(cfg, force=True)


def refresh_codex_usage(cfg):
    """Sin tareas, una consulta mínima a Codex para que el tablero tenga el uso de OpenAI al día (el dato sale del
    fichero de sesión que deja, o de --json si lo trae). Si falla, solo se anota en el log."""
    USAGE_STATE["codex"] = time.time()   # aunque falle, no reintento hasta la próxima vuelta
    c = cfg.get("codex")
    if not c or not shutil.which(c):
        return
    d = os.path.join(cfg["workdir"], "uso")
    os.makedirs(d, exist_ok=True)
    try:
        run([c, "exec", "--skip-git-repo-check", "-s", "read-only", "-C", d, "Responde solo: ok"],
            timeout=120, check=False)
    except (subprocess.SubprocessError, OSError) as e:
        log(f"No he podido consultar el uso de Codex: {e}")
    limits = codex_usage(cfg)
    if limits:
        publish_openai_usage(cfg, limits)
    else:
        log("No he podido leer el uso de Codex.")


def new_usage():
    return {"cost": 0.0, "tokens": 0, "out": 0, "cache": 0, "limits": None}


SPENT_PATH = os.path.join(os.path.dirname(CONFIG_PATH), "gasto-por-conversacion.json")
SPENT_LOCK = threading.Lock()


def add_usage(use, r):
    """Suma lo gastado en `r`. Al retomar una sesión, Claude informa del gasto acumulado desde su inicio, así que solo se
    suma la diferencia con lo que ya se contó de ella (se guarda en el PC: cada turno es una ejecución aparte)."""
    with SPENT_LOCK:
        try:
            with open(SPENT_PATH, encoding="utf-8") as f:
                seen = json.load(f)
        except (OSError, ValueError):
            seen = {}
        _add_usage(use, r, seen)
        try:
            with open(SPENT_PATH + ".nuevo", "w", encoding="utf-8") as f:
                json.dump(seen, f)
            os.replace(SPENT_PATH + ".nuevo", SPENT_PATH)
        except OSError as e:
            log(f"No he podido guardar el gasto de la conversación: {e}")


def _add_usage(use, r, seen):
    keys, sid = ("cost", "tokens", "out", "cache"), r.get("session")
    now = {k: r.get(k) or 0 for k in keys}
    prev = seen.get(sid) if sid else None
    if not prev or now["cost"] < prev["cost"]:
        prev = dict.fromkeys(keys, 0)
    for k in keys:
        use[k] += max(0, now[k] - prev[k])
    if sid and now["cost"]:
        seen[sid] = now
    if r.get("limits"):
        use["limits"] = r["limits"]


HISTORY_SEP = "\n\n---\n\n"
HISTORY_MAX = 60000


def with_history(text, tid, entry):
    """Añade `entry` al final de agent_notes en vez de sustituirlo: así la ficha enseña la charla entera de la tarea
    (informes anteriores y lo que has pedido). Si hay agent_request pendiente, va antes como mensaje tuyo.
    Las entradas se separan con una línea `---`; las tuyas empiezan por «Tú · ». Se recortan las más antiguas."""
    lines, blk = task_in(text, tid)
    old = get_field(lines, blk, "agent_notes") or ""
    req = (get_field(lines, blk, "agent_request") or "").strip()
    parts = [x for x in old.split(HISTORY_SEP) if x.strip()]
    if req:
        parts.append(f"Tú · {datetime.datetime.now().strftime('%d/%m %H:%M')}\n{req[:1500]}")
    parts.append(entry)
    while len(parts) > 1 and len(HISTORY_SEP.join(parts)) > HISTORY_MAX:
        parts.pop(0)
    return HISTORY_SEP.join(parts)[-HISTORY_MAX:]


def usage_fields(text, tid, use):
    """agent_cost y agent_tokens de la tarea, acumulados de todas sus ejecuciones (para los totales del tablero)."""
    if not use["cost"] and not use["tokens"]:
        return {}
    lines, blk = task_in(text, tid)

    def num(k):
        try:
            return float(get_field(lines, blk, k) or 0)
        except ValueError:
            return 0.0
    prev = num("agent_cost")
    if get_field(lines, blk, "agent_cost") is None:   # tarea de antes de llevar la cuenta: el coste de su informe
        m = re.findall(r"coste aproximado: ([\d.]+) USD", get_field(lines, blk, "agent_notes") or "")
        prev = sum(float(x) for x in m)
    return {"agent_cost": round(prev + use["cost"], 4), "agent_tokens": int(num("agent_tokens")) + int(use["tokens"])}


def fmt_tokens(n):
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f} M".replace(".", ",")
    return f"{round(n / 1000)} k" if n >= 1000 else str(n)


WEEKDAYS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")


def limits_line(limits):
    """«Uso restante: 5 h 87 % (se renueva a las 11:00) · semana 95 % (se renueva el lunes a las 08:00)»."""
    parts = []
    for key, label in (("five_hour", "5 h"), ("seven_day", "semana")):
        w = (limits or {}).get(key)
        if not isinstance(w, dict) or w.get("utilization") is None:
            continue
        s = f"{label} {max(0, round(100 - float(w['utilization']) * 100))} %"
        if w.get("resetsAt"):
            t = datetime.datetime.fromtimestamp(int(w["resetsAt"]))
            s += f" (se renueva {'' if key == 'five_hour' else 'el ' + WEEKDAYS[t.weekday()] + ' '}a las {t:%H:%M})"
        parts.append(s)
    return "Uso restante: " + " · ".join(parts) if parts else ""


def usage_summary(use, model=None):
    """Resumen de una ejecución para el informe y el aviso: modelo, coste, tokens y uso restante."""
    eng = getattr(CURRENT, "engine", None)
    bits = [f"Herramienta: {ENGINE_NAMES.get(eng, eng)}" if eng else "",
            f"Modelo: {model}" if model else "",
            f"coste aproximado: {use['cost']:.2f} USD" if use["cost"] else "",
            f"tokens: {fmt_tokens(use['tokens'])} ({fmt_tokens(use['out'])} de salida, "
            f"{fmt_tokens(use['cache'])} leídos de caché)" if use["tokens"] else ""]
    head = "; ".join(b for b in bits if b)
    return "\n".join(x for x in ("(" + head + ")" if head else "", limits_line(use["limits"])) if x)


def create_pr(cfg, repo, d, base, branch, title, body):
    gh = shutil.which("gh")
    if gh:
        # Si la rama ya tiene un pull request abierto (p. ej. tras «Pedir cambios»), se reutiliza y se comenta.
        p = run([gh, "pr", "list", "--repo", repo, "--head", branch, "--state", "open", "--json", "url",
                 "-q", ".[0].url"], cwd=d, check=False)
        url = (p.stdout or "").strip()
        if p.returncode == 0 and url.startswith("http"):
            run([gh, "pr", "comment", url, "--body-file", "-"], cwd=d, check=False, input=body)
            return url
        p = run([gh, "pr", "create", "--repo", repo, "--base", base, "--head", branch, "--title", title,
                 "--body-file", "-"], cwd=d, check=False, input=body)
        url = (p.stdout or "").strip().splitlines()[-1:] or [""]
        if p.returncode == 0 and url[0].startswith("http"):
            return url[0]
        log(f"gh pr create falló: {(p.stderr or p.stdout).strip()[-400:]}")
    # Sin gh: enlace para abrir el pull request con un clic.
    return f"https://github.com/{repo}/compare/{base}...{branch}?expand=1"


BOARD_URL = "https://dhexen.github.io/tablero/"
NTFY_ATTEMPTS, NTFY_RETRY_SECONDS = 3, 5


def ntfy_token(cfg):
    return str(cfg.get("ntfy_token") or os.environ.get("NTFY_TOKEN") or "").strip()


def ntfy_topic_check(cfg):
    """(bien, mensaje) sobre el tema de ntfy: en ntfy.sh cualquiera que lo adivine puede leer los avisos
    y mandarte otros falsos, salvo que el tema esté reservado y se use token."""
    topic = str(cfg.get("ntfy_topic") or "")
    if not topic:
        return True, "Sin aviso por ntfy (ntfy_topic vacío)"
    if ntfy_token(cfg):
        return True, "ntfy con token de acceso"
    kinds = sum(bool(re.search(p, topic)) for p in (r"[a-z]", r"[A-Z]", r"[0-9]"))
    if len(topic) < 20 or kinds < 2:
        return False, (f"El tema de ntfy «{topic[:3]}…» es corto o adivinable: cualquiera que lo acierte lee tus "
                       "avisos. Usa uno largo y aleatorio (p. ej. «python3 -c \"import secrets;print('tablero-'"
                       "+secrets.token_urlsafe(18))\"») o un token (NTFY_TOKEN en secretos)")
    return True, "Tema de ntfy largo y aleatorio (sin token)"


def notify(cfg, title, msg, url=None, kind="ok", task=None):
    """Aviso al móvil con ntfy (https://ntfy.sh).
    kind: arranque (silencioso), inicio, ok y error (prioridad alta). task=(repo, id) enlaza a su ficha.
    Con prioridad baja (2) muchos móviles no enseñan el aviso: solo la usa el «agente en marcha»."""
    topic = cfg.get("ntfy_topic")
    if not topic:
        return
    tags = {"arranque": ["robot"], "inicio": ["robot"], "ok": ["white_check_mark"],
            "error": ["warning"]}[kind]
    priority = {"arranque": 2, "inicio": 4, "ok": 3, "error": 4}[kind]
    board = BOARD_URL + (f"#tarea={task[0]}:{task[1]}" if task else "")
    actions = []
    if url:
        actions.append({"action": "view", "label": "Pull request", "url": url})
    actions.append({"action": "view", "label": "Ver opciones" if kind == "error" else "Tablero", "url": board})
    payload = {"topic": topic, "title": title, "message": msg[:1500], "tags": tags, "priority": priority,
               "click": url or board, "actions": actions}
    headers = {"Content-Type": "application/json"}
    token = ntfy_token(cfg)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    what = f"«{title}» ({kind})"
    error = None
    for attempt in range(1, NTFY_ATTEMPTS + 1):
        try:
            req = urllib.request.Request(cfg.get("ntfy_server", "https://ntfy.sh").rstrip("/"),
                                         data=json.dumps(payload).encode("utf-8"), method="POST", headers=headers)
            with urllib.request.urlopen(req, timeout=15) as resp:
                log(f"Aviso ntfy enviado: {what}, HTTP {resp.status}" + (f" (intento {attempt})" if attempt > 1 else ""))
            return True
        except urllib.error.HTTPError as e:
            error = f"HTTP {e.code}"
            if e.code < 500 and e.code != 429:   # 4xx (tema o token mal): reintentar no sirve
                break
        except Exception as e:
            error = str(e)
        if attempt < NTFY_ATTEMPTS:
            time.sleep(NTFY_RETRY_SECONDS * attempt)
    log(f"No he podido avisar por ntfy {what}: {error}")   # el aviso no debe tumbar al agente
    return False


def first_lines(text, n=4):
    lines = [l for l in text.strip().splitlines() if l.strip()]
    out = "\n".join(lines[:n])
    return out + ("\n…" if len(lines) > n else "")


def checkout_work_branch(d, base, tid, title, existing=None, start=None):
    """Rama de trabajo: la que ya tenía la tarea (si se retoma tras preguntar) o una nueva desde la base (o desde
    `start`, la rama de la tarea de la que sale si aún no está fusionada)."""
    if existing:
        if git(d, "rev-parse", "--verify", "-q", f"refs/heads/{existing}", check=False).returncode == 0:
            git(d, "checkout", "-q", "-f", existing)
            return existing
        if git(d, "rev-parse", "--verify", "-q", f"refs/remotes/origin/{existing}", check=False).returncode == 0:
            git(d, "checkout", "-q", "-f", "-B", existing, f"origin/{existing}")
            return existing
        log(f"No encuentro la rama {existing}; empiezo una nueva.")
    branch = f"agente/{tid.lower()}-{slug(title)}"
    if git(d, "ls-remote", "--heads", "origin", branch).stdout.strip():
        branch += time.strftime("-%Y%m%d-%H%M")
    git(d, "checkout", "-q", "-f", "-B", branch, start or f"origin/{base}")
    git(d, "clean", "-q", "-fd")
    return branch


def parent_start(repo, d, default, tid):
    """Si la tarea sale de otra (`related: T-x`) y esa tiene un pull request
    abierto en este repo, la rama nueva sale de la suya: así parte de sus cambios aunque aún no estén fusionados.
    Devuelve (punto de partida, texto para Claude, texto para el informe) o (None, "", "")."""
    lines, blk = task_in(read_board(d, default) or "", tid)
    rel = (get_field(lines, blk, "related") or "").strip()
    if not rel or rel == tid:
        return None, "", ""
    try:
        plines, pblk = task_in("\n".join(lines), rel)
    except RuntimeError:
        return None, "", ""
    pr = get_field(plines, pblk, "pr") or ""
    m = re.match(r"https://github\.com/([^/]+/[^/]+)/pull/(\d+)", pr)
    if not m or m.group(1).lower() != repo.lower():
        return None, "", ""
    pbranch = open_pr_branch(pr)
    if not pbranch or git(d, "rev-parse", "--verify", "-q", f"refs/remotes/origin/{pbranch}", check=False).returncode:
        return None, "", ""
    return (f"origin/{pbranch}", PARENT_WORK.format(rel=rel, pr=pr, pbranch=pbranch),
            PARENT_REPORT.format(rel=rel, pr=pr))


def own_commits(d, base, branch):
    """Commits de la rama que son de esta tarea: no están en la base ni en las ramas de otras tareas del agente
    (si salió de la rama de otra tarea sin fusionar, los de esa no cuentan para abrir pull request)."""
    others = [r for r in git(d, "for-each-ref", "--format=%(refname)", "refs/remotes/origin/agente/").stdout.split()
              if r != f"refs/remotes/origin/{branch}"]
    return int(git(d, "rev-list", "--count", "HEAD", "--not", f"origin/{base}", *others).stdout.strip() or 0)


def save_branch(d, base, tid, what, branch=None):
    """Commit de lo que Claude dejó sin commit (sin tocar el tablero). Devuelve cuántos commits lleva la rama."""
    head = git(d, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if branch and head != branch:
        raise RuntimeError(f"La carpeta de trabajo está en «{head}» y no en la rama de la tarea «{branch}»; "
                           "no subo nada para no mezclar cambios.")
    # El tablero se deja como estaba en el punto del que salió la rama, para que el pull request no lo toque
    # (la rama principal puede ir por delante si la tarea se retomó tras preguntar).
    if git(d, "ls-files", "-u").stdout.strip():   # fusión a medias: nunca se suben marcas de conflicto
        log(f"{tid}: había una fusión con conflictos a medias; la deshago")
        if git(d, "merge", "--abort", check=False).returncode:
            raise RuntimeError("Ha quedado una fusión con conflictos a medias y no he podido deshacerla.")
    fork = git(d, "merge-base", "HEAD", f"origin/{base}").stdout.strip()
    if git(d, "diff", "--quiet", fork, "--", BOARD, check=False).returncode != 0:
        git(d, "checkout", fork, "--", BOARD)
    git(d, "add", "-A")
    if git(d, "diff", "--cached", "--quiet", check=False).returncode != 0:
        git(d, "commit", "-q", "-m", f"Agente: {what} de {tid}")
    return int(git(d, "rev-list", "--count", f"origin/{base}..HEAD").stdout.strip() or 0)


def branch_from_pr(pr):
    """Rama de un pull request (para «Pedir cambios» en tareas de antes de que el agente guardase la rama)."""
    m = re.search(r"/compare/[^.]+\.\.\.([^?#]+)", pr or "")
    if m:
        return m.group(1)
    m = re.match(r"https://github\.com/([^/]+/[^/]+)/pull/(\d+)", pr or "")
    gh = shutil.which("gh")
    if not m or not gh:
        return None
    p = run([gh, "pr", "view", m.group(2), "--repo", m.group(1), "--json", "headRefName", "-q", ".headRefName"],
            check=False)
    return (p.stdout.strip() or None) if p.returncode == 0 else None


def open_pr_branch(pr):
    """Rama del pull request si sigue abierto (si está fusionado o cerrado, no se reutiliza)."""
    m = re.match(r"https://github\.com/([^/]+/[^/]+)/pull/(\d+)", pr or "")
    gh = shutil.which("gh")
    if not m or not gh:
        return None
    p = run([gh, "pr", "view", m.group(2), "--repo", m.group(1), "--json", "headRefName,state",
             "-q", 'select(.state == "OPEN") | .headRefName'], check=False)
    return (p.stdout.strip() or None) if p.returncode == 0 else None


PARENT_WORK = """

Esta tarea sale de {rel}, cuyo pull request ({pr}) aún no está fusionado. Para que partas de sus cambios, tu rama
sale de la suya ({pbranch}) y no de la rama base: lo que veas de {rel} en git log ya está hecho, no lo rehagas."""

PARENT_REPORT = """

Esta rama sale de la de {rel} ({pr}), que aún no estaba fusionada, así que este pull request lleva también sus
cambios. Si lo fusionas antes que el de {rel}, entran los dos y el de {rel} queda fusionado solo."""

PRIOR_WORK = """

Ya hay trabajo hecho en su rama ({branch}): míralo (`git log --oneline origin/{base}..HEAD`, `git diff --stat
origin/{base}...HEAD`) y parte de ahí."""


GITHUB_REMOTE_RE = re.compile(r"github\.com[:/]+([^/]+/[^/]+?)(?:\.git)?/?$")


def sibling_repos(cfg, repo):
    """Copias de los otros repos del agente junto a la de esta tarea: [(dueño/repo, carpeta)]. Solo clones de verdad
    (no los enlaces de «links» ni los worktrees, que tienen .git como archivo) de repos que el agente conoce."""
    base = os.path.join(cfg["workdir"], "repos")
    known = {r.lower() for r in cfg["repos"]}
    out = []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for name in names:
        sd = os.path.join(base, name)
        if os.path.islink(sd) or not os.path.isdir(os.path.join(sd, ".git")):
            continue
        m = GITHUB_REMOTE_RE.search(git(sd, "remote", "get-url", "origin", check=False).stdout.strip())
        if m and m.group(1).lower() != repo.lower() and m.group(1).lower() in known:
            out.append((m.group(1), sd))
    return out


def publish_siblings(cfg, repo, tid, title, branch, report):
    """Si Claude ha trabajado en la copia de otro repo con una rama del mismo nombre que la de la tarea (ver RULES),
    la sube con las credenciales del agente y abre su pull request allí. Devuelve (líneas para el informe, enlaces a
    los pull requests): el tablero los fusiona junto con el de la tarea al pasarla a «Hecho» (campo pr_otros)."""
    lines, urls = [], []
    for other, sd in sibling_repos(cfg, repo):
        if git(sd, "rev-parse", "--verify", "-q", f"refs/heads/{branch}", check=False).returncode != 0:
            continue
        try:
            # Lo que haya quedado sin commit en sus worktrees (o en la copia, si Claude cambió su rama) va en un commit.
            wts, cur = [], None
            for l in git(sd, "worktree", "list", "--porcelain").stdout.splitlines() + [""]:
                if l.startswith("worktree "):
                    cur = l[9:]
                elif l == f"branch refs/heads/{branch}" and cur:
                    wts.append(cur)
            for wt in wts:
                git(wt, "add", "-A")
                if git(wt, "diff", "--cached", "--quiet", check=False).returncode != 0:
                    git(wt, "commit", "-q", "-m", f"Agente: cambios sin commit de {repo} {tid}")
            git(sd, "fetch", "-q", "origin")
            obase = default_branch(sd)
            ahead = int(git(sd, "rev-list", "--count", f"origin/{obase}..refs/heads/{branch}").stdout.strip() or 0)
            if ahead:
                git(sd, "push", "-q", "-u", "origin", f"refs/heads/{branch}:refs/heads/{branch}")
                body = (f"Cambios en {other} hechos desde la tarea {tid} de {repo} («{title}»).\n\n"
                        f"Informe de la tarea:\n\n{report}")
                url = create_pr(cfg, other, sd, obase, branch, f"{tid} ({repo.split('/')[1]}): {title}", body)
                lines.append(f"- {other}: {ahead} commit(s) en la rama `{branch}`, pull request: {url}")
                if re.search(r"/pull/\d+$", url):
                    urls.append(url)
            # La copia se deja libre: sin el worktree de la tarea y en su rama principal.
            for wt in wts:
                if os.path.realpath(wt) == os.path.realpath(sd):
                    git(sd, "checkout", "-q", "-f", obase, check=False)
                elif ahead:   # ya está en GitHub; si no había nada, se queda por si acaso
                    git(sd, "worktree", "remove", "--force", wt, check=False)
        except Exception as e:
            log(f"{repo} {tid}: no he podido subir la rama {branch} de {other}: {e}")
            lines.append(f"- {other}: no he podido subir la rama `{branch}` ({' '.join(str(e).split())[-300:]}). Está en {sd}; "
                         f"súbela con `git -C {sd} push -u origin {branch}`.")
    return lines, urls


def worktree_tips(d):
    """Worktrees que abre Claude dentro del repo (.worktrees/, los del harness): {carpeta: (rama, commit)}."""
    out, root = {}, os.path.realpath(os.path.join(d, ".worktrees"))
    for block in git(d, "worktree", "list", "--porcelain").stdout.split("\n\n"):
        info = dict(l.split(" ", 1) for l in block.splitlines() if " " in l)
        path = os.path.realpath(info.get("worktree", ""))
        if path.startswith(root + os.sep) and info.get("branch") and os.path.isdir(path):
            out[path] = (info["branch"].removeprefix("refs/heads/"), info.get("HEAD"))
    return out


def gather_worktrees(d, tid, before):
    """Junta en la rama de la tarea lo que Claude haya hecho en sus worktrees, para que nada se quede sin subir.
    Solo los que han cambiado en este turno. Devuelve avisos para el informe."""
    notes = []
    for path, (wb, _) in worktree_tips(d).items():
        git(path, "add", "-A")
        if git(path, "diff", "--cached", "--quiet", check=False).returncode:
            git(path, "commit", "-q", "-m", f"Agente: cambios sin commit de {tid}")
        tip = git(path, "rev-parse", "HEAD").stdout.strip()
        if before.get(path, (None, None))[1] == tip or git(d, "merge-base", "--is-ancestor", tip, "HEAD", check=False).returncode == 0:
            continue
        git(d, "add", "-A")   # lo que haya suelto en la rama de la tarea no debe impedir la fusión
        if git(d, "diff", "--cached", "--quiet", check=False).returncode:
            git(d, "commit", "-q", "-m", f"Agente: cambios sin commit de {tid}")
        if git(d, "merge", "-q", "--no-edit", tip, check=False).returncode == 0:
            continue
        git(d, "merge", "--abort", check=False)
        ref = f"agente/{tid.lower()}-aparte-{slug(wb)}"
        pushed = git(d, "push", "-q", "-f", "origin", f"{tip}:refs/heads/{ref}", check=False).returncode == 0
        notes.append("Claude trabajó también en otra carpeta y choca con esta rama: "
                     + (f"está en la rama `{ref}`." if pushed else f"está solo en el PC, en {path}."))
    return notes


def merge_pr(url):
    """Fusiona un pull request con gh. Devuelve None si queda fusionado, o el motivo."""
    gh = shutil.which("gh")
    if not gh or not re.search(r"/pull/\d+$", url):
        return "no tiene un pull request que se pueda fusionar."
    why = ""
    for attempt in range(5):   # tras subir cambios, GitHub tarda unos segundos en saber si se puede
        p = run([gh, "pr", "view", url, "--json", "state,isDraft,headRefName,headRepositoryOwner,headRepository,mergeable"], check=False)
        try:
            info = json.loads(p.stdout)
        except ValueError:
            return (p.stderr or p.stdout).strip()[-300:] or "GitHub no responde."
        if info["state"] == "MERGED":
            return None
        if info["state"] == "CLOSED":
            return "el pull request está cerrado sin fusionar."
        if info.get("isDraft"):
            run([gh, "pr", "ready", url], check=False)
        if info.get("mergeable") == "CONFLICTING":
            return "tiene conflictos."
        for method in ("--merge", "--squash", "--rebase"):
            p = run([gh, "pr", "merge", url, method], check=False)
            if p.returncode == 0:
                head = info.get("headRefName") or ""
                m = re.match(r"https://github\.com/([^/]+/[^/]+)/pull/", url)
                same = f"{(info.get('headRepositoryOwner') or {}).get('login')}/{(info.get('headRepository') or {}).get('name')}"
                if head.startswith("agente/") and m and same == m.group(1):
                    run([gh, "api", "-X", "DELETE", f"repos/{same}/git/refs/heads/{head}"], check=False)
                return None
            why = (p.stderr or p.stdout).strip()[-300:]
            if "not allowed" not in why.lower():
                break
        time.sleep(5)
    return why or "GitHub no lo fusiona."


def merge_all(*prs):
    """Fusiona los pull requests de la tarea. Devuelve None si quedan todos fusionados, o el primer motivo."""
    urls = list(dict.fromkeys(u for p in prs for u in (p or "").split()))
    if not urls:
        return "no tiene pull request."
    for url in urls:
        why = merge_pr(url)
        if why:
            return why
    return None


def ensure_harness(cfg, d, default):
    """Si el proyecto lleva el harness rsc (.rsc.json), lo instala en esta copia con la versión que fija su rama por
    defecto, que es la aprobada por el usuario. Sus archivos no van en git."""
    p = git(d, "show", f"origin/{default}:.rsc.json", check=False)
    if p.returncode:
        return
    version = str(json.loads(p.stdout).get("catalogVersion") or "")
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        return
    try:
        with open(os.path.join(d, ".rsc", ".version"), encoding="utf-8") as f:
            if f.read().strip() == version:
                return
    except OSError:
        pass
    log(f"{d}: instalo el harness {version}")
    git(d, "checkout", "-q", "-f", "--detach", f"origin/{default}")
    r = run(["npx", "-y", f"@ericrisco/rsc@{version}", "sync", "--target", "claude"], cwd=d, check=False, timeout=600,
            env=claude_env(cfg))
    git(d, "checkout", "-q", "-f", "--", ".", check=False)   # lo que toque de git solo cambia con una tarea revisada
    git(d, "clean", "-q", "-fd", check=False)
    if r.returncode:
        raise RuntimeError(f"no he podido instalar el harness {version}: {(r.stderr or r.stdout).strip()[-400:]}")


def review_work(cfg, repo, d, base, branch, tid, block, use):
    """La revisión que se añade al informe. Lo que el revisor toque en la copia se descarta, y si falla no detiene
    la tarea: se dice en el informe."""
    model = cfg["models"].get("review") or "sonnet"
    name = model.capitalize()
    head = git(d, "rev-parse", "HEAD").stdout.strip()
    live_set(repo, tid, fase=f"revisa {name}")
    log(f"{repo} {tid}: revisión con {model}")
    try:
        r = run_fresh(cfg, d, REVIEW.format(repo=repo, branch=branch, base=base, tid=tid, block=block), model)
        add_usage(use, r)
        text = r["text"][:REVIEW_MAX] if r["ok"] else f"No se ha podido revisar: {r['text'][:500]}"
    except Exception as e:
        log(f"{repo} {tid}: la revisión falló: {e}")
        text = f"No se ha podido revisar: {e}"
    finally:
        git(d, "checkout", "-q", "-f", branch)
        git(d, "reset", "-q", "--hard", head)
        git(d, "clean", "-q", "-fd")
    return f"**Revisión ({name})**\n{text}"


def finish(cfg, repo, d, default, base, branch, tid, title, ok, report, use, model=None, session=None, merge=False,
           worktrees=None, begin=None):
    report += "".join("\n\n" + x for x in gather_worktrees(d, tid, worktrees or {}))
    try:
        others, other_prs = publish_siblings(cfg, repo, tid, title, branch, report)
    except Exception as e:
        log(f"{repo} {tid}: no he podido mirar las copias de otros repos: {e}")
        others, other_prs = [], []
    if others:
        report += "\n\nCambios en otros repos (los ha subido el agente):\n" + "\n".join(others)
    ahead = save_branch(d, base, tid, "cambios sin commit", branch) and own_commits(d, base, branch)
    # `begin` es el commit del que partió este turno: si no ha cambiado nada (solo se ha contestado), no se revisa.
    changed = bool(begin) and (bool(others) or git(d, "rev-parse", "HEAD").stdout.strip() != begin)
    if ok and changed and not merge:
        lines, blk = task_in(read_board(d, default) or "", tid)   # la casilla se puede marcar mientras trabaja
        if str(get_field(lines, blk, "review") or "").lower() == "true":
            section = review_work(cfg, repo, d, base, branch, tid, current_block(d, default, tid), use)
            report = report[:REPORT_MAX - len(section) - 600] + "\n\n" + section
    pr = None
    if ahead:
        git(d, "push", "-q", "-u", "origin", branch)
        pr = create_pr(cfg, repo, d, base, branch, f"{tid}: {title}", report)
    merged = False
    if merge and ok:
        lines, blk = task_in(read_board(d, default) or "", tid)
        why = merge_all(pr or get_field(lines, blk, "pr"), get_field(lines, blk, "pr_otros"), " ".join(other_prs))
        merged = why is None
        if not merged:
            report += f"\n\nTodavía no se ha podido fusionar: {why}"
    gist = first_lines(report)   # para el aviso, sin el resumen de uso (que va aparte)
    summary = usage_summary(use, model)
    if summary:
        report += "\n\n" + summary
    stamp = datetime.datetime.now().strftime("%d/%m %H:%M")
    notes = f"{stamp} · {'' if ok else 'Terminó con problemas. '}{report}"[:REPORT_MAX] + steps_block()

    def pr_otros(text):
        """Pull requests en otros repos (también los de ejecuciones anteriores): el tablero los fusiona al pasar a «Hecho»."""
        prev = (get_field(*task_in(text, tid), "pr_otros") or "").split()
        return " ".join(dict.fromkeys(prev + other_prs)) or None

    def changes(text):
        prs = pr_otros(text)
        ch = {"pr_otros": prs, "status": "hecho" if merged else "revision", "agent_merge": None, "agent": "hecho" if ok else "error", "agent_notes": with_history(text, tid, notes),
              "agent_session": session, "agent_branch": branch, **({"pr": pr} if pr else {}),
              "agent_request": None, "agent_stop": None, "updated": today(), **usage_fields(text, tid, use)}
        if model:
            ch["agent_model"] = model
        if merged:
            ch.update(agent_session=None, agent_branch=None)
        return ch
    try:
        commit_board(d, default, tid, changes, f"Agente: {tid} {'fusionada y hecha' if merged else 'a revisión'}")
    except Exception as e:
        # El trabajo ya está en la rama y en el pull request: que un fallo al escribir el informe no lo oculte.
        log(f"{repo} {tid}: no he podido guardar el informe completo ({e}); guardo lo esencial")
        commit_board(d, default, tid,
                     lambda text: {"status": "hecho" if merged else "revision", "agent_merge": None, "agent": "hecho" if ok else "error", **({"pr": pr} if pr else {}),
                                   "pr_otros": pr_otros(text), "agent_session": session, "agent_branch": branch,
                                   "agent_request": None, "agent_stop": None, "updated": today(), **usage_fields(text, tid, use),
                                   "agent_notes": with_history(text, tid, f"{stamp} · {'Terminado' if ok else 'Terminó con problemas'}. No he "
                                                  "podido guardar aquí el informe completo: está en el pull request.")},
                     f"Agente: {tid} a revisión")
    notify(cfg, f"{tid} · {'fusionada y hecha' if merged else 'lista para revisar' if ok else 'terminó con problemas'}",
           f"{repo.split('/')[1]}: {title}\n\n{gist}" + (f"\n\n{summary}" if summary else ""), pr,
           kind="ok" if ok else "error",
           task=(repo, tid))


ATTACH_RE = re.compile(r"\.board/adjuntos/[^\s\"'#,\]]+")
ATTACH_DIR = ".agente-adjuntos"


def stage_attachments(d, default, tid, block):
    """Copia los adjuntos de la tarea (están en .board/adjuntos/ de la rama por defecto) a una carpeta del repo que
    git ignora, para que Claude pueda abrirlos aunque su rama salga de antes de subirse. Devuelve el texto para el prompt."""
    paths = list(dict.fromkeys(ATTACH_RE.findall(block or "")))
    if not paths:
        return ""
    dest = os.path.join(d, ATTACH_DIR, tid)
    os.makedirs(dest, exist_ok=True)
    try:
        with open(os.path.join(d, ".git", "info", "exclude"), "a+", encoding="utf-8") as f:
            f.seek(0)
            if ATTACH_DIR + "/" not in f.read():
                f.write(f"\n{ATTACH_DIR}/\n")
    except OSError as e:
        log(f"{tid}: no he podido ignorar {ATTACH_DIR}: {e}")
    got = []
    for p in paths:
        r = subprocess.run(["git", "show", f"origin/{default}:{p}"], cwd=d, capture_output=True, timeout=120)
        if r.returncode != 0:
            log(f"{tid}: no encuentro el adjunto {p} en origin/{default}")
            continue
        name = os.path.basename(p)
        with open(os.path.join(dest, name), "wb") as f:
            f.write(r.stdout)
        got.append(f"{ATTACH_DIR}/{tid}/{name}")
    if not got:
        return ""
    return ("\n\nHay archivos adjuntos a la tarea (campo `attachments`: `from: peticion` son muestras de lo que se pide, "
            "`from: respuesta` son archivos que adjunto al contestarte). Los he copiado a estas rutas, que git ignora; "
            "ábrelos con Read y no los añadas a los commits:\n" + "\n".join(f"- {g}" for g in got))


# ---------------------------------------------------------------------------
# Subtareas: el plan las propone, el usuario las aprueba en la ficha y se hacen de una en una.
# `agent_subtasks: true` distingue estas de las que se escriben a mano, que el agente no ejecuta.
# ---------------------------------------------------------------------------
PLAN_BLOCK = re.compile(r"^```subtareas[ \t]*\n(.*?)^```[ \t]*$", re.M | re.S)


def parse_plan_steps(text, limit):
    """Subtareas del último bloque ```subtareas del plan, o None si no hay o no se entiende entero."""
    blocks = PLAN_BLOCK.findall(text.replace("\r\n", "\n"))
    if not blocks:
        return None
    steps = []
    for line in blocks[-1].split("\n"):
        line = line.strip()
        if not line:
            continue
        if not line.startswith("- "):
            return None
        title, _, detail = line[2:].partition("|")
        if not title.strip():
            return None
        step = {"title": title.strip()[:150], "status": "pendiente"}
        if detail.strip():
            step["notes"] = detail.strip()[:1000]
        steps.append(step)
    return steps if 0 < len(steps) <= limit else None


def is_true(value):
    return str(value or "").strip().lower() in ("true", "yes", "si", "sí", "1")


def pending_step(text, tid):
    """(posición, subtareas) de la primera sin hacer de una tarea con plan por subtareas, o (None, [])."""
    lines, blk = task_in(text, tid)
    if not is_true(get_field(lines, blk, "agent_subtasks")):
        return None, []
    items = parse_subtasks(lines, blk) or []
    at = next((i for i, x in enumerate(items) if (x.get("status") or "").lower() != "hecho"), None)
    return (at, items) if at is not None else (None, [])


def mark_step(text, tid, title, **fields):
    """La lista de subtareas con la de ese título (la primera sin hacer) cambiada."""
    lines, blk = task_in(text, tid)
    items = parse_subtasks(lines, blk)
    if items is None:
        raise RuntimeError(f"No sé reescribir las subtareas de {tid} sin estropearlas.")
    for x in items:
        if x.get("title") == title and (x.get("status") or "").lower() != "hecho":
            x.update(fields)
            break
    return items


def step_prompt(text, tid, base, at, items):
    """Lo que necesita saber la conversación nueva de una subtarea, además de la tarea y las reglas."""
    lines, blk = task_in(text, tid)
    entries = [e.split(STEPS_SEP)[0].strip() for e in (get_field(lines, blk, "agent_notes") or "").split(HISTORY_SEP)]
    said = [e.partition("\n")[2].strip() for e in entries if e.startswith("Tú · ")]
    said = "\n\nLo que te he ido contestando en esta tarea:\n- " + "\n- ".join(said)[-2000:] if said else ""
    item = items[at]
    detail = f"\n{item['notes']}" if item.get("notes") else ""
    last = STEP_LAST.format(base=base, done=STEP_DONE) if at + 1 == len(items) else ""
    return STEP.format(n=at + 1, total=len(items), title=item["title"], detail=detail, base=base, tid=tid,
                       said=said, last=last, done=STEP_DONE)


def step_done(text):
    """(¿termina con la marca de subtarea hecha?, el informe sin ella)."""
    lines = text.rstrip().split("\n")
    if lines and lines[-1].strip(" *`._").upper() == STEP_DONE:
        return True, "\n".join(lines[:-1]).rstrip() or "Hecha."
    return False, text


def finish_step(cfg, repo, d, default, base, branch, tid, title, ok, report, use, model, session, at, items,
                worktrees, parent_report):
    """Al acabar un turno de una subtarea: si está hecha y quedan más, se guarda y la tarea vuelve a la cola; si no,
    la tarea acaba como cualquier otra (pull request y «revisión»)."""
    done, report = step_done(report)
    total, name = len(items), items[at]["title"]
    head = f"Subtarea {at + 1}/{total} «{name}»"
    if not (ok and done):
        finish(cfg, repo, d, default, base, branch, tid, title, ok,
               f"Parada en la {head[0].lower()}{head[1:]}: quedan {total - at} sin terminar.\n\n{report}" + parent_report,
               use, model, session, worktrees=worktrees)
        return
    extra = "".join("\n\n" + x for x in gather_worktrees(d, tid, worktrees or {}))
    if save_branch(d, base, tid, "cambios sin commit", branch) and own_commits(d, base, branch):
        git(d, "push", "-q", "-u", "origin", branch)
    result = " ".join(report.replace("**", "").split())[:300]
    stamp = datetime.datetime.now().strftime("%d/%m %H:%M")
    entry = f"{stamp} · {head} hecha.\n\n{report}{extra}{parent_report}"[:REPORT_MAX] + steps_block()
    state = {}

    def changes(text):
        lines, blk = task_in(text, tid)
        stop = is_true(get_field(lines, blk, "agent_stop"))
        moved = (get_field(lines, blk, "status") or "").lower() != "en_curso"
        state.update(stop=stop, go=at + 1 < total and not stop and not moved)
        ch = {"subtasks": mark_step(text, tid, name, status="hecho", result=result)}
        if state["go"]:   # la siguiente, en una conversación nueva
            ch.update(agent="cola", agent_session=None, agent_branch=branch, agent_model=model, agent_request=None,
                      agent_notes=with_history(text, tid, entry), updated=today(), **usage_fields(text, tid, use))
        return ch
    commit_board(d, default, tid, changes, f"Agente: {tid} subtarea {at + 1}/{total} hecha")
    if state["go"]:
        return
    left = total - at - 1
    if left:
        report = (f"{head} hecha. {'La has parado' if state['stop'] else 'La has movido'}: quedan {left} sin hacer."
                  f"\n\n{report}")
    else:
        lines, blk = task_in(read_board(d, default) or "", tid)
        summary = "\n".join(f"- {x['title']}" for x in parse_subtasks(lines, blk) or [])
        report = f"Hechas las {total} subtareas:\n{summary}\n\n{report}"
    # `begin` = de dónde sale la rama: la revisión, si se ha pedido, mira el trabajo de todas las subtareas.
    begin = None if left else git(d, "merge-base", "HEAD", f"origin/{base}").stdout.strip()
    finish(cfg, repo, d, default, base, branch, tid, title, True, report + parent_report, use, model, session,
           worktrees=worktrees, begin=begin)


def finish_plan(cfg, repo, d, default, tid, title, ok, report, use, model, session):
    """El plan se queda en la ficha y la tarea sigue en pendiente hasta que se pase a «En curso»."""
    summary = usage_summary(use, model)
    stamp = datetime.datetime.now().strftime("%d/%m %H:%M")
    full = report + (f"\n\n{summary}" if summary else "")
    proposed = parse_plan_steps(report, int(cfg.get("max_subtasks") or 0)) if ok else None
    heading = f"{stamp} · {'Plan de trabajo.' if ok else 'No he podido preparar el plan.'}"
    steps = steps_block()

    def changes(text):
        lines, blk = task_in(text, tid)
        status = (get_field(lines, blk, "status") or "").lower()
        # Si mientras tanto la has pasado a «En curso», sigue sola; si la has cerrado, no queda nada por hacer.
        agent = "error" if not ok else {"pendiente": "plan", "en_curso": "cola"}.get(status)
        old, ours = parse_subtasks(lines, blk), is_true(get_field(lines, blk, "agent_subtasks"))
        # Solo se escriben donde no haya otras: nunca encima de las tuyas ni de unas ya empezadas.
        free = old == [] or (ours and old is not None and all((x.get("status") or "") == "pendiente" for x in old))
        extra, warning = {}, ""
        if ok and free and proposed:
            extra = {"subtasks": proposed, "agent_subtasks": "true"}
        elif ok and free and ours:   # el plan nuevo ya no se divide
            extra = {"subtasks": [], "agent_subtasks": None}
        if ok and "subtasks" not in extra and PLAN_BLOCK.search(report):
            warning = ("\n\n⚠ No he apuntado las subtareas del plan: "
                       + ("la tarea ya tiene subtareas." if not free else "no he entendido la lista."))
        notes = f"{heading}\n\n{full}{warning}"[:REPORT_MAX] + steps
        return {"agent": agent, "agent_session": session, "agent_model": model, "agent_request": None,
                "agent_stop": None, "agent_notes": with_history(text, tid, notes), "updated": today(),
                **usage_fields(text, tid, use), **extra}
    commit_board(d, default, tid, changes, f"Agente: plan de {tid}")
    notify(cfg, f"{tid} · {'plan listo' if ok else 'no he podido preparar el plan'}",
           f"{repo.split('/')[1]}: {title}\n\n{first_lines(report)}", kind="ok" if ok else "error", task=(repo, tid))


def wait_for_quota(cfg, repo, d, default, base, branch, tid, title, plan, use, model, session, r, request, who="Claude"):
    """Claude se ha quedado sin cuota: la tarea no falla, sigue en la cola con `agent_wait` (hora de renovación) y el
    agente no la recoge hasta entonces. Se guarda el avance y la conversación para seguir donde se quedó."""
    until = r.get("resets_at") or mark_limited(cfg, "claude", None)   # sin hora, se prueba de nuevo pasado un rato
    when = until[11:16] if len(until) >= 16 else until
    if str(until)[:10] != today():
        when = f"{until[8:10]}/{until[5:7]} {when}"
    log(f"{repo} {tid}: sin cuota de {who}; espera hasta {until}")
    try:
        if branch and not plan and save_branch(d, base, tid, "avance antes del límite", branch):
            git(d, "push", "-q", "-u", "origin", branch, check=False)
    except Exception as e:
        log(f"No he podido guardar el avance en la rama: {e}")
    stamp = datetime.datetime.now().strftime("%d/%m %H:%M")
    note = f"{stamp} · Se ha llegado al límite de uso de {who}. La tarea sigue en la cola y se reanudará sola a partir de las {when}."
    commit_board(d, default, tid,
                 lambda text: {"agent": "cola", "agent_wait": until, "agent_session": session, "agent_stop": None,
                               "agent_request": request or None, "updated": today(),
                               **({} if plan else {"agent_branch": branch}), **usage_fields(text, tid, use),
                               "agent_notes": with_history(text, tid, note)},
                 f"Agente: {tid} espera la cuota")
    notify(cfg, f"{tid} · sin cuota de {who}", f"{repo.split('/')[1]}: {title}\n\nSe reanuda a partir de las {when}.",
           kind="error", task=(repo, tid))


def process(cfg, repo, d, default, tid, block_text, title, fields):
    """Un turno de la conversación de la tarea. En «pendiente», Claude solo prepara el plan (modo plan, sin rama ni
    cambios); en «en curso», trabaja en su rama. Cuando Claude para, le toca al usuario."""
    base = cfg["bases"].get(repo, default)
    plan = (fields.get("status") or "").lower() == "pendiente"
    session = fields.get("agent_session") or None
    request = (fields.get("agent_request") or "").strip()   # lo que se contesta o se pide desde la ficha
    work_branch = fields.get("agent_branch") or None
    if not work_branch and fields.get("pr"):
        try:   # la rama de su pull request; si está fusionado o cerrado, no se reutiliza
            work_branch = open_pr_branch(fields["pr"]) or (branch_from_pr(fields["pr"]) if "/compare/" in fields["pr"] else None)
        except Exception as e:
            log(f"{repo} {tid}: no he podido mirar su pull request: {e}")
    phase = "prepara el plan" if plan else "trabajando"
    log(f"{repo} {tid}: {phase} «{title}»" + (" (sigue su conversación)" if session else ""))
    commit_board(d, default, tid, {"agent": "trabajando", "agent_stop": None, "agent_wait": None, "updated": today()},
                 f"Agente: {'plan de' if plan else 'trabajo en'} {tid}")
    CURRENT.task = (repo, default, tid)
    CURRENT.engine = (fields.get("agent_engine") or "claude") if session else None
    CURRENT.steps = []
    live_start(repo, tid, title, phase)
    publish_live(cfg, force=True)
    def announce(resumed):
        notify(cfg, f"{tid} · el PC {'sigue con la tarea' if resumed else 'ha empezado'}",
               f"{repo.split('/')[1]}: {title}" + (f"\n\n«{request[:300]}»" if request else ""), kind="inicio", task=(repo, tid))
    use = new_usage()
    branch = begin = None
    merge = not plan and str(fields.get("agent_merge") or "").lower() == "true"   # «Hecho»: fusionarla y cerrarla
    try:
        git(d, "fetch", "-q", "origin")
        if merge:
            why = merge_all(fields.get("pr"), fields.get("pr_otros"))
            if why is None:
                commit_board(d, default, tid, {"status": "hecho", "agent": "hecho", "agent_merge": None, "agent_session": None,
                                               "agent_branch": None, "agent_request": None, "updated": today()},
                             f"Agente: {tid} fusionada y hecha")
                notify(cfg, f"{tid} · fusionada y hecha", f"{repo.split('/')[1]}: {title}", task=(repo, tid))
                return
            request = MERGE.format(why=why, base=base) + (f"\n\n{request}" if request else "")
        at, items, resume = None, [], False
        if not plan and not merge:
            at, items = pending_step(read_board(d, default) or "", tid)
        if at is not None:
            # Cada subtarea empieza en una conversación nueva; solo se sigue la suya si se quedó a medias.
            resume = bool(session) and items[at].get("status") == "en_curso"
            if not resume:
                session = None
            name = items[at]["title"]
            commit_board(d, default, tid,
                         lambda text: {"subtasks": mark_step(text, tid, name, status="en_curso"), "agent_session": session},
                         f"Agente: {tid} subtarea {at + 1}/{len(items)}")
            live_set(repo, tid, fase=f"subtarea {at + 1}/{len(items)}")
        if not plan:   # al preparar el plan basta con el aviso de que está listo; entre subtareas tampoco se avisa
            if at is None:
                announce(bool(session))
            elif request or (at == 0 and not resume):
                announce(at > 0 or resume)
        try:
            ensure_harness(cfg, d, default)
        except Exception as e:
            log(f"{repo} {tid}: harness: {e}")
            notify(cfg, f"{repo.split('/')[1]}: harness sin instalar", str(e), kind="error", task=(repo, tid))
        worktrees = worktree_tips(d)
        parent_note = parent_report = ""
        if plan:
            ref = f"origin/{work_branch or base}"
            if git(d, "rev-parse", "--verify", "-q", ref, check=False).returncode:
                ref = f"origin/{base}"
            git(d, "checkout", "-q", "-f", "--detach", ref)
            git(d, "clean", "-q", "-fd")
        else:
            start = None
            if not work_branch and base == default:
                try:
                    start, parent_note, parent_report = parent_start(repo, d, default, tid)
                except Exception as e:
                    log(f"{repo} {tid}: no he podido mirar la tarea de la que sale: {e}")
            branch = checkout_work_branch(d, base, tid, title, work_branch, start=start)
            begin = git(d, "rev-parse", "HEAD").stdout.strip()
            open_vscode(cfg, d)
        block = current_block(d, default, tid)
        try:
            attach = stage_attachments(d, default, tid, block)
        except Exception as e:
            log(f"{repo} {tid}: adjuntos: {e}")
            attach = ""
        rules = AWAY + (PLAN if plan else WORK.format(branch=branch, base=base)) + parent_note
        whole = REQUEST.format(tid=tid, block=block)
        if branch and branch == work_branch:
            whole += PRIOR_WORK.format(branch=branch, base=base)
        whole += (f"\n\n{request}" if request else "") + attach + rules   # para una conversación nueva
        if at is not None:
            text = read_board(d, default) or ""
            whole = (REQUEST.format(tid=tid, block=block) + step_prompt(text, tid, base, at, items)
                     + (f"\n\n{request}" if request else "") + attach + rules)
            say = whole if not session else (
                (request or CONTINUE) + attach + f"\n\n(Al acabar la subtarea, termina con la línea {STEP_DONE}.)")
        elif session:   # la conversación ya sabe de qué va: solo lo que has escrito
            say = request
            if not plan and not work_branch:   # el «adelante» tras el plan; ahora toca saber en qué rama se trabaja
                say = GO + (f"\n\n{request}" if request else "") + attach + rules
            elif plan:
                say = (request or CONTINUE) + attach + rules
            else:
                say = (request or CONTINUE) + attach
        else:
            say = whole
        prev_engine = (fields.get("agent_engine") or "claude") if session else None
        inherited = pick_model(cfg, fields.get("agent_model")) if session else None
        if plan:
            chosen = pick_model(cfg, cfg["models"]["plan"], cfg["models"]["default"])
        elif at is not None:   # ni el modelo del plan ni el del proyecto: que no se cuele Opus
            chosen = inherited or pick_model(cfg, cfg["models"]["work"])
        else:
            chosen = inherited or pick_model(cfg, project_model(d, base), cfg["models"]["default"])
        fixed = (fields.get("model") or "").strip() or None
        tried, r = set(), None
        model = pick_model(cfg, fixed) or chosen
        while True:
            engine = pick_engine(cfg, prev_engine, fixed, tried)
            if engine is None:   # ninguna tiene cuota: a esperar a la renovación más próxima
                names = candidate_engines(cfg, prev_engine, fixed)
                until = earliest_renewal(names)
                who = " y ".join(ENGINE_NAMES[e] for e in engines_of(cfg) if e in names)
                wait_for_quota(cfg, repo, d, default, base, branch, tid, title, plan, use, model, session,
                               {**(r or {}), "resets_at": until}, request, who=who)
                return
            CURRENT.engine = engine
            same = engine == prev_engine
            if engine == "codex":   # el modelo de Codex, o el equivalente al de Claude que tocaría
                model = (fixed if engine_of_model(fixed) == "codex" else None) or (
                    (fields.get("agent_model") or "") if same and str(fields.get("agent_model") or "").startswith("codex/") else None) or (
                    "codex/" + (codex_model(cfg, chosen) or "") if codex_model(cfg, chosen) else "codex")
            else:
                model = pick_model(cfg, fixed) or (inherited if same else None) or chosen
            s_prev = session if same else None
            if not s_prev:
                prompt = whole
                if session:   # cambio de herramienta: conversación nueva con lo que hay
                    prompt += handoff(d, default, tid, base, ENGINE_NAMES.get(prev_engine, prev_engine))
                    log(f"{repo} {tid}: relevo de {prev_engine} a {engine}")
                    session = None
            else:
                prompt = say
            r = run_engine(cfg, engine, d, prompt, session=s_prev, model=model, plan=plan)
            if not r["ok"] and s_prev and (r.get("lost_session") or "no conversation found" in r["text"].lower()):
                add_usage(use, r)
                log(f"{repo} {tid}: la conversación ya no está en este PC; empiezo otra")
                session = None
                r = run_engine(cfg, engine, d, whole, model=model, plan=plan)
            add_usage(use, r)
            session = r["session"] or session
            prev_engine = engine
            if not r.get("limited"):
                break
            mark_limited(cfg, engine, r.get("resets_at"))
            tried.add(engine)
            log(f"{repo} {tid}: sin cuota de {ENGINE_NAMES[engine]}")
        log(f"{repo} {tid}: {ENGINE_NAMES[engine]} terminó ({'bien' if r['ok'] else 'con error'})")
        report = r["text"] or f"{ENGINE_NAMES[engine]} terminó sin decir nada."
        if plan:
            finish_plan(cfg, repo, d, default, tid, title, r["ok"], report, use, model, session)
        elif at is not None:
            finish_step(cfg, repo, d, default, base, branch, tid, title, r["ok"], report, use, model, session, at, items,
                        worktrees, parent_report)
        else:
            finish(cfg, repo, d, default, base, branch, tid, title, r["ok"], report + parent_report, use, model, session,
                   merge=merge, worktrees=worktrees, begin=begin)
    except Exception as e:
        log(f"{repo} {tid}: error: {e}\n{traceback.format_exc()}")
        # Guardo la sesión y la rama: desde la ficha se puede «Reintentar donde se quedó» sin empezar de cero.
        try:
            if branch and save_branch(d, base, tid, "avance antes del fallo", branch):
                git(d, "push", "-q", "-u", "origin", branch, check=False)
        except Exception as e3:
            log(f"No he podido guardar el avance en la rama: {e3}")
        failure = (f"El programa del PC falló: {e}" + (f"\n\nEl trabajo hecho está en la rama {branch}." if branch else ""))[:REPORT_MAX]
        try:
            commit_board(d, default, tid,
                         lambda text: {**({} if plan else {"status": "revision", "agent_branch": branch}),
                                       "agent": "error", "agent_session": session, "agent_stop": None, "agent_merge": None,
                                       "agent_request": None, "updated": today(), **usage_fields(text, tid, use),
                                       "agent_notes": with_history(text, tid, f"{datetime.datetime.now().strftime('%d/%m %H:%M')} · {failure}")},
                         f"Agente: {tid} falló")
        except Exception as e2:
            log(f"Tampoco he podido marcar el error en el tablero: {e2}")
        notify(cfg, f"{tid} · el PC falló", f"{repo.split('/')[1]}: {title}\n\n{e}", kind="error",
               task=(repo, tid))
    finally:
        CURRENT.task = CURRENT.engine = None
        live_end(repo, tid)
        publish_live(cfg, force=True)
        git(d, "checkout", "-q", "-f", default, check=False)


# Marca de «cola vacía confirmada»: se toca cada vez que una vuelta completa por todos los repos, sin errores, no
# encuentra tareas en cola. El apagado automático del mini PC (minipc/en-minipc/apagado-inactivo.sh en dhexen/test)
# solo apaga si es reciente: así no se apaga con tareas en cola que el agente no ha podido leer (GitHub caído, red…).
IDLE_MARK = os.path.expanduser(os.environ.get("TABLERO_AGENTE_SIN_COLA", "~/.local/state/tablero-agente/sin-cola"))


def mark_idle():
    try:
        os.makedirs(os.path.dirname(IDLE_MARK), exist_ok=True)
        with open(IDLE_MARK, "w") as f:
            f.write(now_iso() + "\n")
    except OSError as e:
        log(f"No he podido escribir {IDLE_MARK}: {e}")


def scan(cfg, wanted, skip=()):
    """Primera tarea con `agent: <wanted>`: (repo, dir, rama, id, bloque, título, campos del agente) o None."""
    complete, later = not skip, None
    for repo in cfg["repos"]:
        if repo in skip:
            continue
        try:
            d = ensure_clone(cfg, repo)
            git(d, "fetch", "-q", "origin", timeout=120)
            default = default_branch(d)
            text = read_board(d, default)
            if text is None:
                continue
            lines = text.replace("\r\n", "\n").split("\n")
            for b in task_blocks(lines):
                if (get_field(lines, b, "agent") or "").lower() == wanted:
                    block = "\n".join(l[b["F"] - 2:] for l in lines[b["start"]:b["end"]])
                    fields = {k: get_field(lines, b, k)
                              for k in ("agent_session", "agent_branch", "agent_model", "agent_engine", "model", "agent_request", "pr", "pr_otros",
                                        "status", "agent_merge", "agent_subtasks", "agent_wait")}
                    if wanted == "cola" and still_waiting(fields["agent_wait"]):
                        complete = False   # espera la cuota: que el PC no se apague antes de la renovación
                        continue
                    hit = repo, d, default, b["id"], block, get_field(lines, b, "title") or b["id"], fields
                    if (fields["status"] or "").lower() != "pendiente":
                        return hit
                    later = later or hit   # preparar un plan espera a lo que ya está en curso
        except Exception as e:
            complete = False
            log(f"{repo}: no he podido leerlo: {e}")
    if wanted == "cola" and complete and not later:
        mark_idle()
    return later


def recover(cfg):
    """Al arrancar: lo que quedó «trabajando» es de una ejecución que se cortó."""
    while True:
        hit = scan(cfg, "trabajando")
        if not hit:
            return
        repo, d, default, tid = hit[:4]
        pending = (hit[6]["status"] or "").lower() == "pendiente"   # preparaba el plan
        log(f"{repo} {tid}: quedó a medias de una ejecución anterior")
        stamp = datetime.datetime.now().strftime("%d/%m %H:%M")
        commit_board(d, default, tid,
                     lambda text: {**({} if pending else {"status": "revision"}), "agent": "error", "agent_merge": None, "updated": today(),
                                   "agent_notes": with_history(text, tid, f"{stamp} · Se cortó a mitad: se apagó el PC o "
                                                               "se reinició el programa. Puedes reintentarla desde aquí.")},
                     f"Agente: {tid} se cortó")


UPDATE_MARK = os.path.join(os.path.dirname(CONFIG_PATH), ".reinicio-por-actualizacion")


def can_push(d):
    """Push de prueba (--dry-run: no escribe nada) de una rama que no existe; falla si el token no da escritura."""
    return git(d, "push", "--dry-run", "-q", "origin", "HEAD:refs/heads/agente/comprobar-acceso", check=False, timeout=60)


def startup_report(cfg):
    """Comprueba el acceso a GitHub al arrancar y avisa por ntfy (salvo tras una autoactualización si todo va bien)."""
    # Tras arrancar el PC la red tarda unos segundos: espero hasta 5 minutos a poder resolver github.com.
    import socket
    for _ in range(60):
        try:
            socket.getaddrinfo("github.com", 443)
            break
        except OSError:
            time.sleep(5)
    else:
        log("Sin red tras 5 minutos de espera.")
    bad = []
    for repo in cfg["repos"]:
        try:
            d = ensure_clone(cfg, repo)
            p = git(d, "ls-remote", "-q", "--heads", "origin", check=False, timeout=60)
            if p.returncode == 0:   # leer no basta (los repos públicos se leen sin token): ¿puede hacer push?
                p = can_push(d)
            if p.returncode != 0:
                bad.append(f"{repo.split('/')[1]}: {((p.stderr or '').strip().splitlines() or ['?'])[-1]}"[:160])
        except Exception as e:
            bad.append(f"{repo.split('/')[1]}: {e}"[:160])
    after_update = os.path.exists(UPDATE_MARK)
    if after_update:
        os.remove(UPDATE_MARK)
    if bad:
        log("Sin acceso a: " + "; ".join(bad))
        notify(cfg, "El agente no puede acceder a GitHub",
               f"Sin acceso a {len(bad)} de {len(cfg['repos'])} repos:\n" + "\n".join(bad[:5])
               + "\n\nRevisa GH_TOKEN en ~/.config/tablero-agente/secretos.", kind="error")
    elif not after_update:
        notify(cfg, "Agente del tablero en marcha", f"{len(cfg['repos'])} repos accesibles. Esperando tareas.",
               kind="arranque")


UPDATE_PENDING = {"on": False}   # versión nueva bajada: no se recogen tareas y se reinicia al acabar las que hay


def restart_for_update():
    log("Hay versión nueva del agente; reinicio.")
    open(UPDATE_MARK, "w").close()
    sys.exit(0)


def self_update(busy=False):
    """Si el repo tablero tiene versión nueva del agente, la baja y sale: systemd lo vuelve a arrancar.
    Con tareas en marcha (busy) no sale: deja la actualización pendiente para cuando acaben."""
    try:
        before = git(HERE, "rev-parse", "HEAD").stdout.strip()
        git(HERE, "pull", "-q", "--ff-only", timeout=120)
        changed = git(HERE, "diff", "--name-only", before, "HEAD", "--", ".").stdout.strip()
        if changed:
            if not busy:
                restart_for_update()
            UPDATE_PENDING["on"] = True
            log("Hay versión nueva del agente: no recojo más tareas y reinicio al acabar las que están en marcha.")
    except (RuntimeError, subprocess.TimeoutExpired) as e:
        log(f"No he podido actualizar el agente: {e}")


def check(cfg):
    ok = True
    def say(good, msg):
        nonlocal ok
        ok = ok and good
        print(("  OK   " if good else "  FALLA ") + msg)
    print(f"Configuración: {CONFIG_PATH}")
    say(bool(cfg["repos"]), f"{len(cfg['repos'])} repos configurados")
    for tool, name in ((cfg["claude"], "claude"), ("git", "git"), (cfg["code"], "VS Code (code)"), ("gh", "gh (opcional)")):
        path = shutil.which(tool)
        say(bool(path) or name.endswith("(opcional)") or (name.startswith("VS") and not cfg["open_vscode"]),
            f"{name}: {path or 'no está en el PATH'}")
    say(bool(os.environ.get("GH_TOKEN")) or not shutil.which("gh"),
        "GH_TOKEN en secretos (git puede autenticarse sin el llavero)" if os.environ.get("GH_TOKEN") else
        f"Falta GH_TOKEN en {SECRETS_PATH}: tras reiniciar sin iniciar sesión, git no podrá acceder a GitHub")
    if shutil.which(cfg["claude"]):
        try:
            p = run([cfg["claude"], "-p", "Responde solo: OK", "--output-format", "json"],
                    check=False, timeout=180, env=claude_env(cfg), cwd=os.path.expanduser("~"))
            try:
                data = json.loads(p.stdout.strip())
            except ValueError:
                data = {"is_error": True, "result": (p.stderr or p.stdout).strip()[-300:]}
            good = p.returncode == 0 and not data.get("is_error")
            say(good, "Claude responde sin supervisión" if good else
                f"Claude no puede trabajar sin supervisión: {str(data.get('result'))[:300]}\n"
                f"       Ejecuta «claude setup-token» y guarda la línea CLAUDE_CODE_OAUTH_TOKEN=… en {SECRETS_PATH}")
        except subprocess.TimeoutExpired:
            say(False, "Claude no respondió en 3 minutos")
    if shutil.which("gh"):
        p = run(["gh", "api", "user", "--jq", ".login"], check=False, timeout=60)
        say(p.returncode == 0, f"gh accede a GitHub como {p.stdout.strip()}" if p.returncode == 0 else
            "gh no accede a GitHub: revisa GH_TOKEN en secretos o ejecuta «gh auth login»")
    if cfg.get("claude_github"):
        say(True, "AVISO: «claude_github» activado: Claude tiene tus credenciales de GitHub")
    elif cfg["repos"]:
        try:
            d = ensure_clone(cfg, cfg["repos"][0])
            p = run(["git", "push", "--dry-run", "-q", "origin", "HEAD:refs/heads/agente-prueba-sin-credenciales"],
                    cwd=d, check=False, timeout=60, env=claude_env(cfg))
            say(p.returncode != 0, "Claude no puede hacer push a GitHub (trabaja sin credenciales)" if p.returncode
                else "Claude PUEDE hacer push a GitHub: revisa credential.helper o las claves SSH")
        except Exception as e:
            say(False, f"No he podido comprobar que Claude va sin credenciales: {e}")
    topic_ok, topic_msg = ntfy_topic_check(cfg)
    say(topic_ok, topic_msg)
    for repo in cfg["repos"]:
        try:
            d = ensure_clone(cfg, repo)
            git(d, "fetch", "-q", "origin", timeout=120)
            default = default_branch(d)
            pushable = git(d, "push", "--dry-run", "-q", "origin", f"origin/{default}:refs/heads/{default}",
                           check=False).returncode == 0
            has_board = read_board(d, default) is not None
            say(pushable and has_board, f"{repo}: rama {default}"
                + ("" if has_board else f", sin {BOARD}") + ("" if pushable else ", NO puedo hacer push"))
        except Exception as e:
            say(False, f"{repo}: {e}")
    print("Todo listo." if ok else "Hay cosas que arreglar (arriba).")
    return ok


def main():
    cfg = load_config()
    # Secretos (GH_TOKEN, CLAUDE_CODE_OAUTH_TOKEN…) para git, gh y claude: sin ellos, tras reiniciar sin
    # iniciar sesión el llavero de GNOME está cerrado y gh no puede dar credenciales a git.
    os.environ.update(secrets_env())
    if "--probar-aviso" in sys.argv:
        if not cfg.get("ntfy_topic"):
            sys.exit("No hay «ntfy_topic» en la configuración.")
        tests = [("inicio", "T-000 · el PC ha empezado", "test: Así avisa cuando una tarea arranca."),
                 ("ok", "T-000 · lista para revisar", "test: Así te llegará cada tarea terminada.")]
        sent = True
        for kind, title, msg in tests:
            ok = notify(cfg, title, msg, "https://github.com/dhexen/tablero" if kind == "ok" else None, kind=kind,
                        task=("dhexen/tablero", "T-000") if kind != "ok" else None)
            print(f"{kind}: {'enviado' if ok else 'FALLÓ'}")
            sent = sent and ok
            time.sleep(2)
        sys.exit(print("Avisos enviados. Si no te llegan al móvil, mira la sección «Si no llegan los avisos» del README.") if sent else 1)
    if "--comprobar" in sys.argv:
        sys.exit(0 if check(cfg) else 1)
    os.makedirs(cfg["workdir"], exist_ok=True)
    log(f"Agente del tablero en marcha: {len(cfg['repos'])} repos, cada {cfg['interval_seconds']} s")
    # Lo primero, buscar versión nueva: si la instalada tiene un fallo que la tumba más adelante, así se arregla sola.
    if cfg.get("self_update") and "--una-vez" not in sys.argv:
        self_update()
    try:
        ensure_links(cfg)
    except OSError as e:
        log(f"No he podido crear los enlaces a carpetas locales: {e}")
    topic_ok, topic_msg = ntfy_topic_check(cfg)
    if not topic_ok:
        log("Aviso de seguridad: " + topic_msg)
    if cfg.get("claude_github"):
        log("Aviso de seguridad: «claude_github» activado, Claude trabaja con tus credenciales de GitHub.")
    if "--una-vez" not in sys.argv:
        startup_report(cfg)
    recover(cfg)
    if "--una-vez" in sys.argv:
        try:
            hit = scan(cfg, "cola")
            if hit:
                process(cfg, *hit)
        except Exception as e:
            log(f"Error inesperado: {e}\n{traceback.format_exc()}")
        return
    VERSION["commit"] = git(HERE, "log", "-1", "--format=%H", "--", ".", check=False).stdout.strip() or None
    threading.Thread(target=live_publisher, args=(cfg,), daemon=True).start()
    try:   # el uso de OpenAI que ya haya en el PC, sin lanzar nada
        LIVE["openai"] = codex_usage(cfg)
    except Exception as e:
        log(f"No he podido leer el uso de Codex: {e}")
    publish_live(cfg, force=True)   # al arrancar no hay nada en marcha: que el tablero no muestre tareas fantasma
    archived_on = ""                # día en que se archivaron las tareas hechas por última vez
    last_update, running = 0, {}    # running: repo -> hilo con su tarea

    def work(*hit):
        try:
            process(cfg, *hit)
        except Exception as e:
            log(f"Error inesperado: {e}\n{traceback.format_exc()}")
    while True:
        for repo in [r for r, t in running.items() if not t.is_alive()]:
            running.pop(repo)
        if time.time() - DISCOVERY["last"] > 600:
            DISCOVERY["last"] = time.time()
            try:
                discover_repos(cfg)
            except Exception as e:
                log(f"No he podido buscar repos nuevos: {e}")
        # Actualizarse reinicia el agente: si hay tareas en marcha, se esperan (sin recoger nuevas) y luego reinicia.
        if UPDATE_PENDING["on"] and not running:
            restart_for_update()
        if cfg.get("self_update") and not UPDATE_PENDING["on"] and time.time() - last_update > 600:
            last_update = time.time()
            self_update(busy=bool(running))
        hit = None
        if not UPDATE_PENDING["on"] and len(running) < max(1, int(cfg.get("max_parallel") or 1)):
            try:
                hit = scan(cfg, "cola", skip=set(running))
            except Exception as e:
                log(f"Error inesperado: {e}\n{traceback.format_exc()}")
            if hit:
                t = threading.Thread(target=work, args=hit, daemon=True)
                running[hit[0]] = t
                t.start()
                continue
        if not running and archived_on != today():
            archived_on = today()
            archive_boards(cfg)
        mins = int(cfg.get("usage_refresh_minutes") or 0)
        if not running and mins and time.time() - USAGE_STATE["published"] > mins * 60:
            try:
                refresh_usage(cfg)
            except Exception as e:
                log(f"No he podido consultar el uso de Claude: {e}")
        if not running and mins and time.time() - USAGE_STATE.get("codex", 0.0) > mins * 60:
            try:
                refresh_codex_usage(cfg)
            except Exception as e:
                log(f"No he podido consultar el uso de Codex: {e}")
        time.sleep(int(cfg["interval_seconds"]))


CRASH_MARK = os.path.join(os.path.dirname(CONFIG_PATH), ".ultimo-aviso-de-caida")


def report_crash(exc):
    """Si el agente se cae (p. ej. una versión nueva con un fallo), avisa al móvil; como mucho una vez por hora,
    porque systemd lo vuelve a arrancar cada 30 segundos."""
    try:
        if time.time() - os.path.getmtime(CRASH_MARK) < 3600:
            return
    except OSError:
        pass
    try:
        cfg = load_config()
        version = git(HERE, "log", "-1", "--format=%h %s", check=False).stdout.strip()[:80]
        notify(cfg, "El agente no arranca",
               f"{type(exc).__name__}: {exc}\n\nVersión: {version}\nNo recogerá tareas hasta que se arregle "
               "(se reintenta solo cada 30 s y se actualiza solo cuando haya una versión nueva).", kind="error")
        open(CRASH_MARK, "w").close()
    except BaseException:
        pass


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception as exc:
        report_crash(exc)
        try:   # quizá ya hay una versión arreglada: si la baja, sale con 0 y systemd arranca la nueva
            self_update()
        except SystemExit:
            raise
        except Exception:
            pass
        raise
