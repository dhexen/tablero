#!/usr/bin/env python3
"""Agente del tablero: trabaja solo en las tareas que se pasan a «en curso» desde el tablero.

Cada minuto mira el .board/tasks.yaml de cada repo (rama por defecto en GitHub). Cuando
encuentra una tarea con `agent: cola`:

  1. la marca `agent: trabajando` (commit y push, para que el tablero lo enseñe);
  2. crea una rama `agente/<id>-<título>` y abre VS Code en el repo;
  3. lanza Claude Code sin supervisión con la tarea como petición;
  4. sube la rama y abre un pull request;
  5. pasa la tarea a `status: revision` con `agent: hecho` (o `error`), el enlace al pull
     request en `pr` y el informe de Claude en `agent_notes`.

Las tareas se procesan de una en una. Solo usa la biblioteca estándar de Python.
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
DEFAULTS = {
    "repos": [],                 # ["usuario/repo", …]
    "bases": {},                 # {"usuario/repo": "rama"}: de qué rama sale el trabajo si no es la por defecto
    "workdir": "~/tablero-agente",
    "interval_seconds": 60,
    "timeout_minutes": 120,
    "open_vscode": True,
    "claude": "claude",
    "claude_args": ["--dangerously-skip-permissions"],
    "code": "code",
    "ntfy_topic": "",            # opcional: aviso al móvil vía https://ntfy.sh/<tema>
    "recordatorio_minutos": 60,  # repite el aviso de una pregunta sin responder cada tantos minutos (0 = nunca)
    "self_update": True,         # hace git pull del repo tablero y se reinicia si hay versión nueva
    "clone_url": "https://github.com/{repo}.git",
    # Carpetas locales (no están en GitHub) que algún repo usa con una ruta relativa como «../rpg-books»:
    # {"rpg-books": "~/Documentos/proyecto/rol/rpg-books"} crea ese enlace junto a las copias del agente.
    "links": {},
    # Modelo de Claude en cada fase: el análisis va con Opus, que decide con cuál implementar («modelo» en su JSON):
    # Opus salvo que vea que la tarea es mecánica o que la hace igual de bien uno más barato. Un campo `model` en la
    # tarea, puesto desde el tablero, manda sobre eso.
    "models": {"plan": "opus", "default": "opus", "allowed": ["haiku", "sonnet", "opus"]},
    "model_guide": True,         # mantiene la pauta de modelos en el CLAUDE.md de cada repo (rama por defecto)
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
    # Si Claude para sin haber acabado (sin informe, con error o con subtareas pendientes) y sin preguntas, el agente
    # retoma su sesión y le pide que siga, que busque cómo resolver el error o que pregunte; como mucho estas veces.
    "max_continues": 3,
    # Si un tramo con un modelo barato se encuentra un problema, el modelo del análisis lo estudia y rehace el plan;
    # como mucho estas veces por ejecución (después lo remata en la revisión final).
    "max_replans": 2,
    # Con un cambio de al menos estas líneas (añadidas + quitadas), la tarea no se da por acabada hasta que Claude
    # haya pedido una revisión independiente (subagente o skill de revisión); se le pide igual que si no hubiera
    # acabado, dentro de «max_continues». 0 = no se exige.
    "review_min_lines": 40,
    # Cada 10 min busca repos de los mismos dueños con .board/tasks.yaml que no estén en «repos» (p. ej. los creados
    # con «Añadir proyecto» en el tablero) y los añade; se guardan en repos-descubiertos.json. «ignore_repos» los excluye.
    "discover_repos": True,
    "ignore_repos": [],
    # Lo que Claude aprende en una tarea (cómo se prueba, rarezas del entorno…) se apunta en el CLAUDE.md de la rama
    # base del repo, en una sección «Notas del agente», para que las tareas siguientes empiecen sabiéndolo.
    "learn": True,
    "max_learned_notes": 40,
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
    mine = cfg.get("models") or {}
    if str(mine.get("plan", "")).lower() == "sonnet" and str(mine.get("default", "")).lower() == "sonnet":
        # Lo que traía config.ejemplo.json antes de pasar a Opus por defecto: se toma como «sin elegir».
        mine = {k: v for k, v in mine.items() if k not in ("plan", "default")}
    cfg["models"] = {**DEFAULTS["models"], **mine}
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
    """Primer modelo de `wanted` que esté en la lista de permitidos («haiku», «sonnet», «opus»…)."""
    allowed = [str(m).lower() for m in cfg["models"]["allowed"]]
    return next((m for m in (str(w or "").strip().lower() for w in wanted) if m in allowed), None)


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


def commit_board(d, branch, tid, changes, message, post=None):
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
        if not ch and not post:
            return
        out = set_fields(text, tid, ch) if ch else text
        if post:
            out = post(out)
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
RULES = """Estás trabajando SIN SUPERVISIÓN en el repo {repo}, en la rama {branch} (sale de {base}).
Nadie está mirando la pantalla: no uses herramientas para preguntar. Si necesitas que decida yo, sigue las
instrucciones de abajo para dejarme preguntas; las responderé desde el tablero.

Tarea {tid} del tablero, tal como está ahora en .board/tasks.yaml:

```yaml
{block}
```

Reglas de esta sesión (mandan sobre lo que diga la sección «Tablero de tareas» del CLAUDE.md):
- No edites .board/tasks.yaml ni cambies de rama: la tarea y sus subtareas las actualiza el agente.
- No hagas push ni abras pull requests: lo hace el agente.
- Las subtareas «Decidir: …» con `answer` son decisiones que ya he tomado: síguelas.
- Trabaja con la misma autonomía que en una sesión interactiva de Visual Studio Code: tienes todas las herramientas
  (shell, web, subagentes). Si la tarea implica buscar información, descargar o consultar fuentes, ejecutar el
  proyecto, escribir y lanzar tests o comprobar el resultado, hazlo tú sin pedir permiso. Si te ofreces a hacer
  algo útil que entra en la tarea, hazlo. Las preguntas solo para decisiones que de verdad no puedes tomar.
- Usa TODO el arsenal de Claude Code, igual que en VS Code: razona a fondo antes de actuar, las skills disponibles
  (invócalas con la herramienta Skill cuando encajen), los subagentes (en paralelo para trabajo independiente),
  búsqueda web, tests, y revisa tu propio trabajo. Si algo falla, diagnostica la causa y búscale otra vía en vez
  de rendirte o de entregar una versión recortada. Aplican el CLAUDE.md del repo y tus ajustes de usuario.
- Si te pido mockups, maquetas o una página para elegir entre opciones, déjalos como HTML autocontenido en la rama
  y en tu informe dame DIRECTAMENTE la URL que podré abrir antes de fusionar (con la rama de esta tarea):
  https://htmlpreview.github.io/?https://github.com/{repo}/blob/{branch}/<ruta>.html . Tras fusionar, la de GitHub Pages
  si el repo la usa. No me mandes a abrir el fichero en local."""

PLAN = RULES + """

FASE 1 · ANÁLISIS. Todavía no cambies ningún archivo.
Lee la tarea y el código que haga falta y decide cómo abordarla:
- Si la tarea es de diagnóstico, investigación o consejo (algo falla y no se sabe por qué, «qué me recomiendas»,
  «ayúdame a entender…»), antes del plan razona sobre el caso concreto como lo harías en una conversación: qué
  dicen los síntomas que da (fíjate en los detalles: qué falla y qué no, cuándo), qué hipótesis explican eso,
  ordenadas por probabilidad, y qué prueba confirmaría o descartaría cada una. El plan y lo que construyas deben
  salir de esas hipótesis, no ser una solución genérica. Piensa también en cómo lo va a usar la persona (qué
  tiene que hacer ella, en qué equipo, durante cuánto tiempo, qué te tiene que devolver) y que el resultado se
  lo ponga fácil.
- Si tiene varios pasos, divídela en subtareas (entre 2 y 7, títulos cortos de una línea). Si es sencilla, no hace
  falta. Si la tarea ya tiene subtareas, consérvalas (mismos títulos y estado) y añade solo las que falten.
- Pregunta SOLO si hay una decisión que cambia de verdad el resultado y que no puedes deducir del código ni de la
  tarea. Cada pregunta con 2-4 opciones concretas. Si puedes decidir tú de forma razonable, decide y no preguntes.

- Asigna a cada subtarea («modelo») el modelo más barato que la haga igual de bien. Las subtareas se hacen en
  orden, en esta misma conversación, cada una con su modelo (quien haga una ve todo lo anterior, incluido este
  plan). Si hay subtareas con modelos distintos, al final tú (Opus) revisas todo el trabajo, corriges y escribes
  el informe; si todas van con el mismo modelo, ese hace la tarea entera, revisión e informe incluidos (no bajes
  todas a uno barato si el conjunto necesita criterio). Si un modelo barato se encuentra un problema que el plan
  no preveía, vuelves tú a analizarlo y rehacer el plan. Criterio:
  - "haiku": cambios pequeños y mecánicos (textos, configuración, renombrar, formato, un arreglo de pocas líneas).
  - "sonnet": ejecutar algo que el plan deja decidido, sin criterio propio (un cambio acotado y bien entendido,
    tests o documentación de algo ya hecho).
  - "opus": pensar el problema, diagnosticar, diseñar, investigar o decidir sobre la marcha. Ante la duda, "opus".
  Para que el que venga detrás pueda trabajar sin adivinar, si una subtarea va con haiku o sonnet deja en el
  plan lo que haya decidido para ella (archivos, enfoque). «modelo» general: el de la tarea si no tiene subtareas.

Explica el plan en pocas líneas y termina el mensaje con este bloque (listas vacías si no hay):
```json
{{"modelo": "opus | sonnet | haiku", "subtareas": [{{"title": "…", "status": "pendiente", "modelo": "opus | sonnet | haiku"}}], "preguntas": [{{"pregunta": "…", "por_que": "…", "opciones": ["…", "…"]}}]}}
```"""

IMPLEMENT_RULES = """- Haz commits en esta rama a medida que avances, con mensajes claros en español.
- Delega en subagentes (en paralelo si son independientes) cuando ayude: investigación, exploración amplia, revisión
  independiente de tu trabajo. Model "haiku" solo para buscar o leer código y tareas mecánicas; para razonar o
  escribir código, el modelo por defecto. No los lances para lo que resuelves con pocas llamadas.
- Si el proyecto tiene tests o build, ejecútalos antes de acabar y arregla lo que rompas; si no los hay y la
  tarea los justifica, escribe los que hagan falta. Comprueba el resultado real (ejecútalo, mira la salida), no
  des por bueno algo que no has visto funcionar.
- Haz la tarea completa, con todos los pasos que implique (buscar, escribir, probar, documentar): no te quedes en
  una versión mínima. Cuanto más se complique, más importante es dejar el informe claro de lo que queda.
- Si te bloquea una decisión que solo puedo tomar yo, deja hecho y con commit lo que puedas y termina con:
  ```json
  {"preguntas": [{"pregunta": "…", "por_que": "…", "opciones": ["…", "…"]}]}
  ```
- Cada vez que empieces o acabes una subtarea, escribe en `.agente-progreso.json` (en la raíz del repo; git lo
  ignora, no lo añadas a los commits) la lista COMPLETA de subtareas con su estado actual, con los mismos títulos que
  en el plan: [{"title": "…", "status": "en_curso"}, {"title": "…", "status": "hecho"}, …]. Estados: «pendiente»,
  «en_curso» o «hecho». El agente lo lleva al tablero cada minuto para que se vea cómo avanzas.
- Mientras trabajas, ve contando en una frase o dos qué haces y por qué antes de cada paso importante (el tablero
  enseña esas frases como «Paso a paso», sin código ni salidas de órdenes).
- Si en esta petición hay cosas nuevas que no estaban en las subtareas, añádelas en «subtareas» (título corto,
  con su estado) para que el tablero las muestre. Si una de las peticiones es demasiado grande para esta tarea
  (varios días de trabajo, un proyecto en sí mismo), no la hagas aquí: descríbela en «tareas_nuevas» con todo lo
  pedido (title, description, why) y se creará una tarea aparte relacionada (T-001b…). Haz en esta lo demás.
"""

IMPLEMENT_END = """- Antes de dar la tarea por acabada, pide una revisión independiente, como harías en VS Code: lanza un subagente
  (herramienta Agent) o la skill de revisión de código, y dale la petición y dónde está el trabajo (esta rama, el
  diff respecto a la rama base), pero NO tus conclusiones, para que lo lea sin tu sesgo y busque fallos reales.
  Comprueba lo que encuentre, corrige lo que sea real y cuenta en el informe qué encontró y qué arreglaste. Solo
  si el cambio es trivial (unas pocas líneas sin lógica) basta con que lo revises tú. El agente comprueba en el
  registro de la sesión que la revisión se ha hecho.
- Si no, tu ÚLTIMO mensaje es el informe para el pull request y el tablero, en español. Escríbelo con la misma
  riqueza y las mismas explicaciones que darías en una sesión de Visual Studio Code: no lo resumas en tres líneas.
  Explica qué has hecho y por qué, qué has descubierto, qué has comprobado (con los resultados reales), decisiones
  tomadas y alternativas descartadas, próximos pasos si quedan y qué debería revisar yo. El tablero lo muestra a
  pantalla completa y entiende Markdown: usa tablas (`| a | b |`) para comparar o listar datos, bloques de código
  con su lenguaje para órdenes, salidas y fragmentos, **negritas**, `código en línea`, listas y enlaces. Para
  mostrar cifras que se entienden mejor en gráfico (comparativas, evolución, reparto) puedes añadir un bloque
  ```chart con JSON: {"type": "bar" o "line", "title": "…", "unit": "…", "data": [{"label": "…", "value": 1}]}
  (para varias series: "series": [{"name": "…", "data": [{"label": "…", "value": 1}]}]). Solo si aporta; texto o
  tabla si basta.
  Escríbelo para mí, que no he visto cómo trabajabas, no para quien revisa el código: empieza por lo que me sirve.
  Formato (el tablero enseña cada título `## …` como una sección plegable): una primera frase con el estado
  («Terminado. …») y lo esencial en una o dos frases más; después secciones con títulos `## …` que encajen con
  lo que has hecho, en el orden en que me sirven. Si tengo que hacer algo yo (lanzar un script, probar algo,
  devolverte datos), lo primero es una sección que me lo explique paso a paso con las órdenes exactas
  (p. ej. «## Cómo usarlo», «## Durante la prueba», «## Qué me tienes que mandar»). Después, según aplique, qué
  has hecho y por qué, qué has descubierto o sospechas, qué has comprobado, decisiones y qué queda o qué revisar.
  No metas secciones vacías ni de relleno. Termínalo con este bloque JSON (el tablero lo quita del informe; no lo
  menciones): el estado de las subtareas (mismos títulos que en el plan) y lo aprendido:
  ```json
  {"subtareas": [{"title": "…", "status": "hecho"}],
   "tareas_nuevas": [{"title": "…", "description": "…", "why": "…"}],
   "aprendizajes": ["…"], "obsoletas": ["…"]}
  ```
- «aprendizajes» (0 a 3, lo normal es ninguno o uno): solo lo que no se deduce leyendo el código y le ahorraría
  tiempo a quien haga la próxima tarea en este repo: cómo se ejecutan los tests o el build, órdenes que fallan o
  se cuelgan en esta máquina, dependencias o carpetas externas, convenciones que no están escritas. Una frase
  cada uno. Nada sobre esta tarea en concreto ni lo que ya diga el CLAUDE.md. El agente los apunta en la sección
  «Notas del agente» del CLAUDE.md: no la edites tú.
- «obsoletas»: notas de esa sección (copiadas tal cual) que hayas comprobado que ya no son ciertas."""

IMPLEMENT = "FASE 2 · IMPLEMENTACIÓN. Implementa ahora la tarea siguiendo el plan.\n" + IMPLEMENT_RULES + IMPLEMENT_END

# Implementación por tramos: subtareas seguidas con el mismo modelo van juntas en una ejecución.
STEP = """FASE 2 · IMPLEMENTACIÓN POR TRAMOS (tramo {n}). Ahora trabajas con el modelo «{model}». Haz SOLO estas
subtareas del plan, en orden:
{items}
Las demás las harán después otras ejecuciones (quizá con otro modelo); no las empieces. En las reglas de abajo,
«la tarea» son estas subtareas. Si para hacer bien las
tuyas descubres que el plan no se sostiene o falta algo, hazlo si es pequeño y cuéntalo; si es grande, añádelo
como subtarea nueva.
"""

STEP_END = """- Si te encuentras un problema que el plan no preveía y que no es trivial (el enfoque no funciona, hay que tomar una
  decisión de diseño, un error que no sabes resolver, falta algo grande), NO improvises: haz commit de lo que tengas
  y termina explicándolo en «problema» (qué pasa, qué has probado, qué crees que haría falta). El modelo que hizo
  el plan lo analizará y lo rehará. Lo pequeño y evidente, arréglalo tú y cuéntalo.
- Al acabar tus subtareas, márcalas «hecho» en `.agente-progreso.json` y termina con un mensaje breve: qué has
  hecho, qué has comprobado y lo que deba saber quien siga (decisiones, rarezas, lo que falte). Sin informe largo:
  el informe final lo escribe la última ejecución. Termina con:
  ```json
  {"subtareas": [{"title": "…", "status": "hecho"}], "problema": ""}
  ```"""

REPLAN = """REPLANIFICACIÓN. El tramo {n}, hecho con el modelo «{model}», se ha encontrado con un problema que el plan no
preveía:

{problem}

Ahora trabajas tú, el modelo que hizo el plan. No cambies archivos todavía salvo para investigar. Mira qué hay hecho
en la rama (git log, git diff) y analiza el problema: la causa, las soluciones posibles y cuál es mejor. Después
decide cómo seguir:
- Si se resuelve dentro de esta tarea, rehaz el plan: da la lista COMPLETA de subtareas en el orden en que deben
  hacerse (las hechas también, como «hecho»; las que ya no tengan sentido, «hecho» y explícalo), con las nuevas o
  cambiadas donde toquen (títulos cortos), cada una con su «modelo» con el mismo criterio que en el análisis. Deja
  escrito lo que hayas decidido para que quien las haga no tenga que adivinar.
- Si es demasiado grande para esta tarea (otro proyecto, varios días), descríbelo en «tareas_nuevas», con sus
  subtareas y el modelo de cada una, y sigue con lo demás de esta.
- Si hace falta que decida yo, pregunta (2-4 opciones concretas).
Explica en pocas líneas qué pasa y qué has decidido, y termina con:
```json
{{"subtareas": [{{"title": "…", "status": "pendiente", "modelo": "opus | sonnet | haiku"}}],
 "tareas_nuevas": [{{"title": "…", "description": "…", "why": "…", "subtareas": [{{"title": "…", "modelo": "…"}}]}}],
 "preguntas": [{{"pregunta": "…", "por_que": "…", "opciones": ["…", "…"]}}]}}
```"""

LAST_STEP = """Eres el último tramo. Al acabar tus subtareas (y cualquier subtarea anterior que haya quedado sin hacer),
revisa el trabajo completo de la rama como lo haría otra persona, también lo que hicieron modelos más baratos
({cheap}): `git log`, `git diff {base}...HEAD`, y que funcione de verdad. Corrige lo que encuentres y escribe el
informe final.
"""

REVIEW = """FASE 3 · REVISIÓN E INFORME. Ahora trabajas tú con «{model}». Parte de las subtareas las hicieron modelos más
baratos ({cheap}). Revisa el trabajo completo de la rama (`git log`, `git diff {base}...HEAD`) como lo haría otra
persona: que cumpla lo pedido y el plan, que funcione de verdad (ejecútalo y mira la salida) y que no haya errores,
cabos sueltos ni nada recortado. Corrige lo que encuentres, haz lo que quede pendiente y escribe el informe final.
"""

CONTINUE = """La ejecución anterior acabó sin terminar la tarea: {why}

Sigue donde lo dejaste (mira git log, el estado de la rama y lo que tengas en marcha). Una tarea solo se da por
acabada si está terminada, si necesitas que decida yo o si hay un error que no puedes resolver. Si algo falla, busca
la causa y prueba soluciones antes de rendirte; si de verdad no puedes seguir sin una decisión o una acción mía
(p. ej. algo físico), termina con el JSON de «preguntas» explicando qué necesitas. Si alguna subtarea no tiene
sentido hacerla, márcala «hecho» y explica en el informe por qué. Al acabar, informe y JSON final como antes.

"""


LIMIT_RE = re.compile(r"usage limit|rate.?limit|hit your limit|límite de uso|credit balance", re.I)


def changed_lines(d, base):
    """Líneas añadidas + quitadas en la rama respecto a la base, con lo que no tenga commit."""
    total = 0
    for args in (("diff", "--shortstat", f"origin/{base}...HEAD"), ("diff", "--shortstat", "HEAD")):
        p = git(d, *args, check=False)
        total += sum(int(x) for x in re.findall(r"(\d+) (?:insertion|deletion)", p.stdout or ""))
    return total


def asked_review(sid):
    """Si en la sesión Claude ha lanzado un subagente o una skill de revisión (revisión independiente)."""
    path = session_transcript(sid) if sid else None
    if not path:
        return True   # sin registro no lo puedo comprobar: no bloqueo
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if '"tool_use"' not in line:
                continue
            try:
                content = (json.loads(line).get("message") or {}).get("content")
            except ValueError:
                continue
            for c in content if isinstance(content, list) else []:
                if not isinstance(c, dict) or c.get("type") != "tool_use":
                    continue
                name, inp = c.get("name"), c.get("input") or {}
                if name in ("Agent", "Task") or (name == "Skill" and "review" in str(inp.get("skill", "")).lower()):
                    return True
    return False


def unfinished(r, data, d, cfg=None, session=None, base=None):
    """Por qué no se puede dar por acabada esta ejecución de Claude, o None si sí (terminada, con preguntas, parada
    por el usuario o sin uso de la suscripción, que no se arregla insistiendo). Con cfg, sesión y base, además exige
    la revisión independiente si el cambio es grande."""
    if r.get("stopped") or clean_questions(data.get("preguntas")):
        return None
    text = str(r.get("text") or "")
    if LIMIT_RE.search(text):
        return None
    if not r.get("ok"):
        return "terminó con un error: " + " ".join(text.split())[-600:]
    subs = clean_subtasks(data.get("subtareas"))
    if not subs:
        try:
            with open(os.path.join(d, PROGRESS_FILE), encoding="utf-8") as f:
                raw = json.load(f)
            subs = clean_subtasks(raw.get("subtareas") if isinstance(raw, dict) else raw)
        except (OSError, ValueError):
            subs = []
    left = [x["title"] for x in subs if x["status"] != "hecho" and not x["title"].lower().startswith("decidir")]
    if left:
        return "quedan subtareas sin hacer: " + "; ".join(left)
    need = int((cfg or {}).get("review_min_lines") or 0)
    if need and base and changed_lines(d, base) >= need and not asked_review(session):
        return ("no has pedido la revisión independiente. Lanza ahora un subagente (herramienta Agent) o la skill "
                "de revisión con la petición y el diff de la rama, sin tus conclusiones; corrige lo que encuentre y "
                "vuelve a escribir el informe completo con lo que encontró")
    return None


ANSWERED = """Seguimos con la tarea {tid}: o he respondido a tus preguntas en el tablero, o la sesión se cortó y te
pido que continúes donde lo dejaste (mira qué hay ya hecho en la rama con git log). Así está ahora la tarea; las
subtareas «Decidir» con `answer` son mis respuestas:

```yaml
{block}
```

"""

CHANGES = """Te pido cambios en la tarea {tid}, sobre lo que ya hiciste en esta rama ({branch}). Sigue en la misma rama:
el pull request se actualizará solo. Esto es lo que quiero que cambies:

> {request}

Así está ahora la tarea:

```yaml
{block}
```

En las instrucciones de abajo, «la tarea» son estos cambios.

"""

CHANGES_NEW = """En esta rama ya hay trabajo hecho para la tarea (míralo con git log y git diff contra la rama base).
Te pido cambios sobre ese trabajo. Sigue en la misma rama: el pull request se actualizará solo. Esto es lo que quiero:

> {request}

En las instrucciones de abajo, «la tarea» son estos cambios.

"""

SUB_STATUSES = ("pendiente", "en_curso", "revision", "hecho")
SUB_MODELS = ("haiku", "sonnet", "opus")   # de más barato a más caro


def clean_subtasks(items):
    out = []
    for it in items if isinstance(items, list) else []:
        if isinstance(it, str):
            it = {"title": it}
        if not isinstance(it, dict) or not str(it.get("title") or "").strip():
            continue
        st = str(it.get("status") or "pendiente").strip().lower()
        sub = {"title": " ".join(str(it["title"]).split())[:200], "status": st if st in SUB_STATUSES else "pendiente"}
        model = str(it.get("modelo") or it.get("model") or "").strip().lower()
        if model in SUB_MODELS:
            sub["model"] = model
        out.append(sub)
    return out[:15]


def clean_new_tasks(items):
    """Tareas nuevas que propone Claude cuando una petición es demasiado grande para esta tarea."""
    out = []
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict) or not str(it.get("title") or "").strip():
            continue
        out.append({"title": " ".join(str(it["title"]).split())[:120],
                    "description": str(it.get("description") or "").strip()[:2000],
                    "why": str(it.get("why") or "").strip()[:600],
                    "subtasks": [{**x, "status": "pendiente"} for x in clean_subtasks(it.get("subtareas"))]})
    return out[:3]


def add_related_tasks(text, parent, items):
    """Añade al final de tasks.yaml tareas pendientes relacionadas con `parent` (T-013 → T-013b, T-013c…).
    Devuelve (texto nuevo, ids creados)."""
    eol = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(eol)
    trailing = bool(lines) and lines[-1] == ""
    if trailing:
        lines.pop()
    blocks = task_blocks(lines)
    if not blocks or not items:
        return text, []
    base = re.sub(r"[a-z]+$", "", parent)
    taken = {b["id"] for b in blocks}
    ids, new, F = [], [], blocks[-1]["F"]
    for it in items:
        nid = next(f"{base}{c}" for c in "bcdefghijklmnopqrstuvwxyz" if f"{base}{c}" not in taken)
        taken.add(nid)
        ids.append(nid)
        why = (it["why"].rstrip(". ") + ". " if it["why"] else "") + f"Sale de una petición hecha en {parent}."
        fields = [("id", nid), ("title", it["title"]), ("description", it["description"] or it["title"]),
                  ("why", why), ("status", "pendiente"), ("related", parent), ("updated", today())]
        for n, (k, v) in enumerate(fields):
            new.append(" " * (F - 2) + ("- " if n == 0 else "  ") * 1 + f"{k}: {yaml_value(v)}" if n == 0
                       else " " * F + f"{k}: {yaml_value(v)}")
        if it.get("subtasks"):   # con su modelo cada una, si el análisis lo dio
            new += [" " * F + "subtasks:"] + render_items(it["subtasks"], F)
    at = blocks[-1]["end"]
    lines[at:at] = new
    return eol.join(lines) + (eol if trailing else ""), ids


def clean_questions(items):
    out = []
    for q in items if isinstance(items, list) else []:
        if not isinstance(q, dict) or not str(q.get("pregunta") or "").strip():
            continue
        title = " ".join(str(q["pregunta"]).split())
        if not title.lower().startswith("decidir"):
            title = "Decidir: " + title
        opts = [" ".join(str(o).split())[:200] for o in (q.get("opciones") or []) if str(o).strip()][:6]
        out.append({"title": title[:300], "status": "pendiente", "notes": str(q.get("por_que") or "").strip()[:600],
                    "options": opts})
    return out[:6]


def merge_subtasks(existing, updates):
    """Aplica estados y añade subtareas nuevas sin perder notas, opciones ni respuestas de las que ya había."""
    out = [dict(x) for x in existing]
    by_title = {x.get("title"): x for x in out}
    for u in updates:
        if u["title"] in by_title:
            by_title[u["title"]]["status"] = u["status"]
            if u.get("model"):
                by_title[u["title"]]["model"] = u["model"]
        else:
            out.append(dict(u))
            by_title[u["title"]] = out[-1]
    return out


def task_in(text, tid):
    lines = text.replace("\r\n", "\n").split("\n")
    blk = next((b for b in task_blocks(lines) if b["id"] == tid), None)
    if not blk:
        raise RuntimeError(f"La tarea {tid} ya no está en {BOARD}.")
    return lines, blk


def subtasks_change(text, tid, updates, extra=()):
    """Cambio de `subtasks` para commit_board: mezcla `updates` y añade `extra` (preguntas)."""
    if not updates and not extra:
        return {}
    lines, blk = task_in(text, tid)
    existing = parse_subtasks(lines, blk)
    if existing is None:   # formato que no sé reescribir: solo añado las preguntas al final
        return {"subtasks": ("append", list(extra))} if extra else {}
    merged = merge_subtasks(existing, updates)
    titles = {x.get("title") for x in merged}
    merged += [dict(q) for q in extra if q["title"] not in titles]
    return {"subtasks": merged} if merged != existing else {}


PROGRESS_FILE = ".agente-progreso.json"
PROGRESS_SENT = {}   # (dir, id) -> último contenido subido


def git_exclude(d, name):
    """Que git ignore `name` en este clon (.git/info/exclude), sin tocar el .gitignore del repo."""
    try:
        with open(os.path.join(d, ".git", "info", "exclude"), "a+", encoding="utf-8") as f:
            f.seek(0)
            if name not in f.read().split("\n"):
                f.write(f"\n{name}\n")
    except OSError as e:
        log(f"No he podido ignorar {name}: {e}")


def sync_progress(d, default, tid):
    """Si Claude ha cambiado .agente-progreso.json, sube los estados de las subtareas al tablero."""
    try:
        with open(os.path.join(d, PROGRESS_FILE), encoding="utf-8") as f:
            raw = f.read()
    except OSError:
        return
    if PROGRESS_SENT.get((d, tid)) == raw:
        return
    try:
        data = json.loads(raw)
    except ValueError:
        return   # a medio escribir: el minuto que viene
    subs = clean_subtasks(data.get("subtareas") if isinstance(data, dict) else data)
    if not subs:
        return
    commit_board(d, default, tid, lambda text: subtasks_change(text, tid, subs), f"Agente: avance de {tid}")
    PROGRESS_SENT[(d, tid)] = raw


def current_block(d, default, tid):
    git(d, "fetch", "-q", "origin")
    lines, blk = task_in(read_board(d, default) or "", tid)
    return "\n".join(l[blk["F"] - 2:] for l in lines[blk["start"]:blk["end"]])


def extract_json(text):
    """Saca el último bloque ```json``` del mensaje de Claude. Devuelve (datos o {}, texto sin el bloque)."""
    for m in reversed(list(re.finditer(r"```json\s*(.*?)```", text, re.S))):
        try:
            data = json.loads(m.group(1))
        except ValueError:
            continue
        if isinstance(data, dict):
            return data, (text[:m.start()] + text[m.end():]).strip()
    return {}, text.strip()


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
        files = {"estado.json": {"updated": now_iso(), "tareas": tareas}}
        for d in tareas:
            if d.get("sesion"):
                d["conversacion"] = conv_file(d["repo"], d["id"])
        if LIVE["limits"]:
            files["uso.json"] = {"updated": LIVE["limits_at"], **LIVE["limits"]}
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


def live_publisher(cfg):
    """Hilo que sube el estado cada 30 s si cambió, y cada minuto mientras haya tareas (para ver que el PC sigue vivo)."""
    while True:
        time.sleep(10)
        with LIVE["lock"]:
            busy = bool(LIVE["tasks"])
            if busy and time.time() - LIVE["pushed"] > 60:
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


def run_claude(cfg, d, prompt, session=None, model=None):
    """Lanza Claude Code sin supervisión. Devuelve {ok, text, session, cost, tokens, out, cache, limits}."""
    args = [cfg["claude"], "-p", prompt, "--output-format", "stream-json", "--verbose", *cfg.get("claude_args", [])]
    if model:
        args += ["--model", model]
    if session:
        args += ["--resume", session]
    task = getattr(CURRENT, "task", None)
    if task and session:
        live_set(task[0], task[2], sesion=session)

    def every_minute():
        try:   # subtareas que Claude va marcando en .agente-progreso.json
            sync_progress(d, task[1], task[2])
        except Exception as e:
            log(f"{task[0]} {task[2]}: no he podido subir el avance de las subtareas: {e}")
        return stop_requested(*task)
    p = run_until_result(args, d, int(cfg["timeout_minutes"]) * 60, claude_env(cfg),
                         on_event=lambda e: live_event(e, task),
                         should_stop=every_minute if task else None)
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
    if text.rstrip(".").lower() in ("", "no response requested"):   # sin informe: no se da por acabada
        return {"ok": False, "text": "Claude terminó sin dejar informe: puede que se cortara a mitad. Reintenta donde "
                "se quedó para que siga.", "session": data.get("session_id") or session,
                "cost": float(data.get("total_cost_usd") or 0), "tokens": tokens, "out": out, "cache": cache,
                "limits": limits}
    return {"ok": not data.get("is_error") and (p.returncode == 0 or p.lingered),
            "text": text,
            "session": data.get("session_id") or session,
            "cost": float(data.get("total_cost_usd") or 0), "tokens": tokens, "out": out, "cache": cache,
            "limits": limits}


USAGE_STATE = {"published": 0.0}


def usage_repo(cfg):
    return cfg.get("usage_repo") or next((r for r in cfg["repos"] if r.split("/")[-1] == "tablero"), None)


def publish_usage(cfg, limits):
    """Deja el último uso de la suscripción en uso.json, en una rama aparte del repo del tablero con un solo commit
    (se reescribe cada vez: no llena el historial ni toca la rama principal)."""
    if not usage_repo(cfg) or not limits:
        return
    with LIVE["lock"]:
        LIVE["limits"] = {k: limits[k] for k in ("five_hour", "seven_day") if isinstance(limits.get(k), dict)}
        LIVE["limits_at"] = now_iso()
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


def new_usage():
    return {"cost": 0.0, "tokens": 0, "out": 0, "cache": 0, "limits": None}


def add_usage(use, r):
    for k in ("cost", "tokens", "out", "cache"):
        use[k] += r.get(k) or 0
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
    bits = [f"Modelo: {model}" if model else "",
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
# Preguntas sin responder: (repo, id) -> (hora del último aviso, título, preguntas). Solo en memoria.
PENDING_QUESTIONS = {}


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
    kind: arranque (silencioso), inicio, ok, pregunta, recordatorio y error (prioridad alta). task=(repo, id) enlaza a su ficha.
    Con prioridad baja (2) muchos móviles no enseñan el aviso: solo la usa el «agente en marcha»."""
    topic = cfg.get("ntfy_topic")
    if not topic:
        return
    tags = {"arranque": ["robot"], "inicio": ["robot"], "ok": ["white_check_mark"], "pregunta": ["question"],
            "error": ["warning"], "recordatorio": ["alarm_clock"]}[kind]
    priority = {"arranque": 2, "inicio": 4, "ok": 3, "pregunta": 5, "error": 4, "recordatorio": 5}[kind]
    board = BOARD_URL + (f"#tarea={task[0]}:{task[1]}" if task else "")
    actions = []
    if url:
        actions.append({"action": "view", "label": "Pull request", "url": url})
    actions.append({"action": "view", "label": {"pregunta": "Responder", "error": "Ver opciones"}.get(kind, "Tablero"), "url": board})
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


def checkout_work_branch(d, base, tid, title, existing=None):
    """Rama de trabajo: la que ya tenía la tarea (si se retoma tras preguntar) o una nueva desde la base."""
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
    git(d, "checkout", "-q", "-f", "-B", branch, f"origin/{base}")
    git(d, "clean", "-q", "-fd")
    return branch


def save_branch(d, base, tid, what, branch=None):
    """Commit de lo que Claude dejó sin commit (sin tocar el tablero). Devuelve cuántos commits lleva la rama."""
    head = git(d, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if branch and head != branch:
        raise RuntimeError(f"La carpeta de trabajo está en «{head}» y no en la rama de la tarea «{branch}»; "
                           "no subo nada para no mezclar cambios.")
    # El tablero se deja como estaba en el punto del que salió la rama, para que el pull request no lo toque
    # (la rama principal puede ir por delante si la tarea se retomó tras preguntar).
    fork = git(d, "merge-base", "HEAD", f"origin/{base}").stdout.strip()
    if git(d, "diff", "--quiet", fork, "--", BOARD, check=False).returncode != 0:
        git(d, "checkout", fork, "--", BOARD)
    git(d, "add", "-A")
    if git(d, "diff", "--cached", "--quiet", check=False).returncode != 0:
        git(d, "commit", "-q", "-m", f"Agente: {what} de {tid}")
    return int(git(d, "rev-list", "--count", f"origin/{base}..HEAD").stdout.strip() or 0)


def reordered(change, plan):
    """Cambio de subtareas con las del plan rehecho en su orden (las demás, como decisiones, delante)."""
    subs = change.get("subtasks")
    if not isinstance(subs, list):
        return change
    pos = {x["title"]: i for i, x in enumerate(plan)}
    return {**change, "subtasks": [x for x in subs if x.get("title") not in pos]
            + sorted((x for x in subs if x.get("title") in pos), key=lambda x: pos[x["title"]])}


def create_related(repo, d, default, tid, items):
    """Crea ya las tareas relacionadas (p. ej. antes de quedarse esperando respuesta, para que no se pierdan)."""
    try:
        commit_board(d, default, tid, {}, f"Agente: tareas relacionadas con {tid}",
                     post=lambda text: add_related_tasks(text, tid, items)[0])
        log(f"{repo} {tid}: tareas relacionadas creadas: " + "; ".join(t["title"] for t in items))
    except Exception as e:
        log(f"{repo} {tid}: no he podido crear las tareas relacionadas: {e}")


def board_subtasks(d, default, tid):
    """Subtareas de la tarea tal como están ahora en el tablero (con su modelo si lo tienen)."""
    lines, blk = task_in(read_board(d, default) or "", tid)
    return clean_subtasks(parse_subtasks(lines, blk) or [])


def model_steps(cfg, subs, fallback):
    """Tramos de la implementación: [(modelo, [títulos])], con las subtareas pendientes seguidas que van con el
    mismo modelo juntas. Las que no tienen modelo (o uno no permitido) van con `fallback`."""
    steps = []
    for x in subs:
        if x["status"] == "hecho" or x["title"].lower().startswith("decidir"):
            continue
        m = pick_model(cfg, x.get("model")) or fallback
        if steps and steps[-1][0] == m:
            steps[-1][1].append(x["title"])
        else:
            steps.append((m, [x["title"]]))
    return steps


def run_steps(cfg, repo, d, default, base, branch, tid, title, session, subs, model, use, attach, intro=""):
    """Implementación con un modelo por subtarea. Si las pendientes van todas con el mismo modelo, una sola ejecución
    como siempre. Si no, va por tramos (subtareas seguidas con el mismo modelo), cada uno en una ejecución de la misma
    sesión con su modelo. Si un tramo se encuentra un problema que el plan no preveía (o acaba con error), vuelve el
    modelo del análisis (Opus) a estudiarlo y rehace el plan: subtareas nuevas con su modelo, una tarea nueva
    relacionada o preguntas; como mucho `max_replans` veces. La última ejecución la hace Opus: revisa todo y escribe
    el informe, como último tramo si le toca o en una revisión aparte.
    Devuelve (prompt, modelo, sesión, tareas nuevas) de esa última ejecución, que lanza run_task, o None si ya ha
    dejado la tarea esperando respuesta o parada."""
    steps = model_steps(cfg, subs, model)
    if len({m for m, _ in steps}) < 2:
        return intro + IMPLEMENT + attach, (steps[0][0] if steps else model), session, []
    top = pick_model(cfg, cfg["models"]["plan"], cfg["models"]["default"]) or steps[-1][0]
    rank = lambda m: SUB_MODELS.index(m) if m in SUB_MODELS else len(SUB_MODELS)
    items = lambda titles: "\n".join(f"- {t}" for t in titles)
    max_replans = int(cfg.get("max_replans", 2))
    used, tried, new_tasks, replans, n = set(), set(), [], 0, 0

    def handoff(r, data, note):
        """Si la ejecución se paró o deja preguntas, deja la tarea así y devuelve True."""
        if r.get("stopped"):
            finish(cfg, repo, d, default, base, branch, tid, title, False,
                   "La has parado desde el tablero durante la implementación.", [], use, model, session,
                   new_tasks=new_tasks)
            return True
        if LIMIT_RE.search(str(r.get("text") or "")):   # sin uso de la suscripción: insistir no lo arregla
            finish(cfg, repo, d, default, base, branch, tid, title, False, str(r.get("text") or "").strip(), [], use,
                   model, session, new_tasks=new_tasks)
            return True
        questions = clean_questions(data.get("preguntas"))
        if r["ok"] and questions:
            if new_tasks:   # que no se pierdan mientras espera respuesta
                create_related(repo, d, default, tid, new_tasks)
                new_tasks.clear()
            wait_for_answers(cfg, repo, d, default, base, branch, tid, title, session, questions,
                             clean_subtasks(data.get("subtareas")), note, model, use)
            return True
        return False

    log(f"{repo} {tid}: implementación por tramos: " + " → ".join(f"{m or 'por defecto'} ({len(t)})" for m, t in steps))
    while n < 15:   # tope de seguridad: cada vuelta hace al menos una subtarea nueva
        steps = model_steps(cfg, [x for x in subs if x["title"] not in tried], model)
        if not steps or (len(steps) == 1 and steps[0][0] == top):
            break
        m, titles = steps[0]
        n += 1
        tried.update(titles)
        used.add(m)
        log(f"{repo} {tid}: tramo {n} con {m or 'el modelo por defecto'}: {'; '.join(titles)[:200]}")
        live_set(repo, tid, fase=f"tramo {n} ({m or 'por defecto'})")
        r = run_claude(cfg, d, (intro if n == 1 else "") + STEP.format(n=n, model=m or "por defecto", items=items(titles))
                       + IMPLEMENT_RULES + STEP_END + attach, session=session, model=m)
        add_usage(use, r)
        session = r["session"] or session
        data, note = extract_json(r["text"])
        new_tasks += clean_new_tasks(data.get("tareas_nuevas"))
        try:
            sync_progress(d, default, tid)
            done = clean_subtasks(data.get("subtareas"))
            if done:
                commit_board(d, default, tid, lambda text: subtasks_change(text, tid, done), f"Agente: avance de {tid}")
        except Exception as e:
            log(f"{repo} {tid}: no he podido subir el avance de las subtareas: {e}")
        if handoff(r, data, note):
            return None
        problem = str(data.get("problema") or "").strip()
        if not problem and not r["ok"]:
            problem = "La ejecución acabó con un error: " + " ".join(str(r.get("text") or "").split())[-600:]
        if problem:
            if m == top or replans >= max_replans:
                log(f"{repo} {tid}: problema en el tramo {n}; lo resuelve la ejecución final ({top})")
                break
            replans += 1
            log(f"{repo} {tid}: problema en el tramo {n} ({m}); {top} lo analiza y rehace el plan ({replans}/{max_replans})")
            live_set(repo, tid, fase=f"replanifica ({top})")
            r = run_claude(cfg, d, REPLAN.format(n=n, model=m or "por defecto", problem=problem[:2000]) + attach,
                           session=session, model=top)
            add_usage(use, r)
            session = r["session"] or session
            data, note = extract_json(r["text"])
            new_tasks += clean_new_tasks(data.get("tareas_nuevas"))
            if handoff(r, data, note):
                return None
            if not r["ok"]:
                log(f"{repo} {tid}: la replanificación falló; sigue la ejecución final")
                break
            plan = clean_subtasks(data.get("subtareas"))
            if plan:
                commit_board(d, default, tid, lambda text: reordered(subtasks_change(text, tid, plan), plan),
                             f"Agente: plan rehecho en {tid}")
                tried.difference_update(x["title"] for x in plan if x["status"] != "hecho")   # las que rehace el plan
        try:
            subs = board_subtasks(d, default, tid)
        except Exception as e:
            log(f"{repo} {tid}: no he podido releer las subtareas: {e}")
    try:   # también si se salió del bucle a medias: lo que añadiera el último tramo
        subs = board_subtasks(d, default, tid)
    except Exception as e:
        log(f"{repo} {tid}: no he podido releer las subtareas: {e}")
    cheap = ", ".join(sorted({x for x in used if x and x != top}, key=rank)) or "otros"
    steps = model_steps(cfg, [x for x in subs if x["title"] not in tried], model)
    if len(steps) == 1 and steps[0][0] == top:
        live_set(repo, tid, fase=f"último tramo ({top}) e informe")
        return (STEP.format(n=n + 1, model=top, items=items(steps[0][1])) + LAST_STEP.format(cheap=cheap, base=base)
                + IMPLEMENT_RULES + IMPLEMENT_END + attach, top, session, new_tasks)
    live_set(repo, tid, fase=f"revisión e informe ({top})")
    return REVIEW.format(model=top, cheap=cheap, base=base) + IMPLEMENT_RULES + IMPLEMENT_END + attach, top, session, new_tasks


def wait_for_answers(cfg, repo, d, default, base, branch, tid, title, session, questions, plan, note, model, use):
    """Deja las preguntas en la tarea, guarda el avance y espera a que se respondan desde el tablero."""
    if save_branch(d, base, tid, "avance antes de preguntar", branch):
        git(d, "push", "-q", "-u", "origin", branch)
    stamp = datetime.datetime.now().strftime("%d/%m %H:%M")
    summary = usage_summary(use, model)
    notes = (f"{stamp} · Necesito que decidas {'esto' if len(questions) == 1 else 'estas cosas'} para seguir. {note}"
             + (f"\n\n{summary}" if summary else ""))[:REPORT_MAX] + steps_block()

    def changes(text):
        ch = {"agent": "esperando", "agent_session": session, "agent_branch": branch, "agent_model": model,
              "agent_notes": with_history(text, tid, notes), "agent_request": None, "agent_stop": None, "updated": today(),
              **usage_fields(text, tid, use)}
        ch.update(subtasks_change(text, tid, plan, questions))
        return ch
    commit_board(d, default, tid, changes, f"Agente: {tid} espera respuesta")
    log(f"{repo} {tid}: {len(questions)} pregunta(s); espero respuesta")
    notify(cfg, f"{tid} · necesita tu respuesta",
           f"{repo.split('/')[1]}: {title}\n\n" + "\n".join("• " + q["title"].removeprefix("Decidir: ") for q in questions)
           + (f"\n\n{limits_line(use['limits'])}" if use["limits"] else ""), kind="pregunta", task=(repo, tid))
    PENDING_QUESTIONS[(repo, tid)] = (time.time(), title, [q["title"] for q in questions])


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


PRIOR_WORK = """

Esta tarea ya tiene un pull request abierto con trabajo de ejecuciones anteriores, y estás en su misma rama
({branch}). Antes de nada mira qué hay hecho (`git log --oneline {base}..HEAD`, `git diff --stat {base}...HEAD`, el
informe anterior en `agent_notes`) y parte de ahí: no rehagas lo que ya está ni empieces de cero."""


def finish(cfg, repo, d, default, base, branch, tid, title, ok, report, subs, use, model=None, session=None,
           learned=None, new_tasks=None):
    ahead = save_branch(d, base, tid, "cambios sin commit", branch)
    pr = None
    if ahead:
        git(d, "push", "-q", "-u", "origin", branch)
        pr = create_pr(cfg, repo, d, base, branch, f"{tid}: {title}", report)
    else:
        report += "\n\n(No hay cambios: no he abierto pull request.)"
    if learned:
        try:
            added = save_learned_notes(cfg, repo, d, base, tid, clean_notes(learned.get("aprendizajes")),
                                       clean_notes(learned.get("obsoletas"), 10))
            if added:
                report += "\n\nApuntado en el CLAUDE.md para las próximas tareas:\n" + "\n".join(f"- {x}" for x in added)
        except Exception as e:
            log(f"{repo} {tid}: no he podido apuntar lo aprendido en CLAUDE.md: {e}")
    created = []
    if new_tasks:
        def post(text):
            out, ids = add_related_tasks(text, tid, new_tasks)
            created[:] = ids
            return out
        try:
            commit_board(d, default, tid, {}, f"Agente: tareas relacionadas con {tid}", post=post)
        except Exception as e:
            log(f"{repo} {tid}: no he podido crear las tareas relacionadas: {e}")
        if created:
            subs = list(subs) + [{"title": f"Ampliado en {i}: {t['title']}"[:200], "status": "pendiente"}
                                 for i, t in zip(created, new_tasks)]
            report += "\n\nTareas nuevas relacionadas (en pendiente): " + ", ".join(
                f"{i} «{t['title']}»" for i, t in zip(created, new_tasks))
    gist = first_lines(report)   # para el aviso, sin el resumen de uso (que va aparte)
    summary = usage_summary(use, model)
    if summary:
        report += "\n\n" + summary
    stamp = datetime.datetime.now().strftime("%d/%m %H:%M")
    notes = f"{stamp} · {'Terminado' if ok else 'Terminó con problemas'}. {report}"[:REPORT_MAX] + steps_block()

    def changes(text):
        keep = bool(pr) or not ok   # para pedir cambios o reintentar donde se quedó
        ch = {"status": "revision", "agent": "hecho" if ok else "error", "pr": pr, "agent_notes": with_history(text, tid, notes),
              "agent_session": session if keep else None, "agent_branch": branch if keep else None,
              "agent_request": None, "agent_stop": None, "updated": today(), **usage_fields(text, tid, use)}
        if model:
            ch["agent_model"] = model
        ch.update(subtasks_change(text, tid, subs))
        return ch
    try:
        commit_board(d, default, tid, changes, f"Agente: {tid} a revisión")
    except Exception as e:
        # El trabajo ya está en la rama y en el pull request: que un fallo al escribir el informe no lo oculte.
        log(f"{repo} {tid}: no he podido guardar el informe completo ({e}); guardo lo esencial")
        commit_board(d, default, tid,
                     lambda text: {"status": "revision", "agent": "hecho" if ok else "error", "pr": pr,
                                   "agent_session": session if pr or not ok else None,
                                   "agent_branch": branch if pr or not ok else None,
                                   "agent_request": None, "agent_stop": None, "updated": today(), **usage_fields(text, tid, use),
                                   "agent_notes": with_history(text, tid, f"{stamp} · {'Terminado' if ok else 'Terminó con problemas'}. No he "
                                                  "podido guardar aquí el informe completo: está en el pull request.")},
                     f"Agente: {tid} a revisión")
    notify(cfg, f"{tid} · {'lista para revisar' if ok else 'terminó con problemas'}",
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
            "`from: respuesta` son archivos que adjunto al responder tus preguntas o al pedir cambios; los llamados «Pregunta N · …» ilustran mi respuesta a la N-ésima pregunta «Decidir»). Los he copiado a estas rutas, que git ignora; "
            "ábrelos con Read y no los añadas a los commits:\n" + "\n".join(f"- {g}" for g in got))


def process(cfg, repo, d, default, tid, block_text, title, fields):
    base = cfg["bases"].get(repo, default)
    session = fields.get("agent_session") or None
    request = (fields.get("agent_request") or "").strip()     # «Pedir cambios al PC» desde el tablero
    work_branch = fields.get("agent_branch") or (branch_from_pr(fields.get("pr")) if request else None)
    resuming = bool(session) or bool(request and work_branch)
    # Vuelve a «En curso» (el tablero olvida sesión y rama) pero tiene un pull request abierto: se sigue en su rama.
    prior = None
    if not resuming and fields.get("pr"):
        try:
            prior = open_pr_branch(fields.get("pr"))
        except Exception as e:
            log(f"{repo} {tid}: no he podido mirar su pull request: {e}")
    verb = "aplica los cambios que pediste en" if request else ("retoma" if resuming else "empieza")
    log(f"{repo} {tid}: {verb} «{title}» (rama base {base})")
    commit_board(d, default, tid, {"agent": "trabajando", "agent_stop": None, "updated": today()},
                 f"Agente: {'cambios pedidos en' if request else ('retomo' if resuming else 'empiezo')} {tid}")
    CURRENT.task = (repo, default, tid)
    CURRENT.steps = []
    live_start(repo, tid, title, "cambios pedidos" if request else ("implementación" if resuming else "análisis"))
    publish_live(cfg, force=True)
    notify(cfg, f"{tid} · el PC {'aplica tus cambios' if request else ('retoma la tarea' if resuming else 'ha empezado')}",
           f"{repo.split('/')[1]}: {title}" + (f"\n\n«{request[:300]}»" if request else ""), kind="inicio", task=(repo, tid))
    use = new_usage()
    step_tasks = []   # tareas nuevas que salen al replanificar un tramo
    branch = None
    try:
        git(d, "fetch", "-q", "origin")
        branch = checkout_work_branch(d, base, tid, title, work_branch if resuming else prior)
        if prior and branch == prior:
            log(f"{repo} {tid}: tiene un pull request abierto; sigo en su rama {branch}")
        git_exclude(d, PROGRESS_FILE)
        if not resuming:
            try:
                os.remove(os.path.join(d, PROGRESS_FILE))
            except OSError:
                pass
        PROGRESS_SENT.pop((d, tid), None)
        open_vscode(cfg, d)
        fmt = {"repo": repo, "branch": branch, "base": base, "tid": tid}
        try:
            git(d, "fetch", "-q", "origin")
            attach = stage_attachments(d, default, tid, current_block(d, default, tid))
        except Exception as e:
            log(f"{repo} {tid}: adjuntos: {e}")
            attach = ""
        if prior and branch == prior:
            attach += PRIOR_WORK.format(branch=branch, base=base)
        manual = pick_model(cfg, fields.get("model"))   # fijado a mano desde el tablero: manda
        if not resuming:
            plan_model = pick_model(cfg, cfg["models"]["plan"])
            r = run_claude(cfg, d, PLAN.format(block=block_text, **fmt) + attach, model=plan_model)
            add_usage(use, r)
            if not r["ok"]:
                return finish(cfg, repo, d, default, base, branch, tid, title, False,
                              ("La has parado desde el tablero durante el análisis." if r.get("stopped")
                               else "Falló el análisis de la tarea: " + r["text"]), [], use, plan_model, r["session"])
            data, plan_text = extract_json(r["text"])
            subs, questions = clean_subtasks(data.get("subtareas")), clean_questions(data.get("preguntas"))
            model = manual or pick_model(cfg, data.get("modelo"), cfg["models"]["default"])
            log(f"{repo} {tid}: análisis ({plan_model or 'modelo por defecto'}): {len(subs)} subtarea(s) "
                f"({', '.join(x.get('model') or '-' for x in subs)}), {len(questions)} pregunta(s); "
                f"modelo general {model or 'por defecto'}"
                + (" (fijado a mano)" if manual else ""))
            if questions:
                return wait_for_answers(cfg, repo, d, default, base, branch, tid, title, r["session"], questions,
                                        subs, plan_text, model, use)
            commit_board(d, default, tid,
                         lambda text: {**subtasks_change(text, tid, subs), **({"agent_model": model} if model else {})},
                         f"Agente: plan de {tid}")
            live_set(repo, tid, fase="implementación")
            out = run_steps(cfg, repo, d, default, base, branch, tid, title, r["session"], [] if manual else subs,
                            model, use, attach)
            if out is None:   # ya espera respuesta o se paró
                return
            prompt, model, session, step_tasks = out
        else:
            model = manual or pick_model(cfg, fields.get("agent_model"), cfg["models"]["default"])
            if request and session:
                prompt = CHANGES.format(tid=tid, branch=branch, request=request, block=current_block(d, default, tid)) + IMPLEMENT + attach
            elif request:   # tarea de antes de guardar la sesión: conversación nueva sobre su rama
                prompt = (RULES.format(block=current_block(d, default, tid), **fmt) + "\n\n"
                          + CHANGES_NEW.format(request=request) + IMPLEMENT + attach)
            else:   # tras responder: sigue por tramos con lo que quede, cada subtarea con su modelo
                intro = ANSWERED.format(tid=tid, block=current_block(d, default, tid))
                out = run_steps(cfg, repo, d, default, base, branch, tid, title, session,
                                [] if manual else board_subtasks(d, default, tid), model, use, attach, intro)
                if out is None:
                    return
                prompt, model, session, step_tasks = out
        # Al retomar una sesión con --resume se puede cambiar de modelo: el análisis y la implementación van aparte.
        r = run_claude(cfg, d, prompt, session=session, model=model)
        if not r["ok"] and session and "conversation" in r["text"].lower():
            add_usage(use, r)
            log(f"{repo} {tid}: no puedo retomar la sesión de Claude; empiezo una nueva con todo el contexto")
            r = run_claude(cfg, d, RULES.format(block=current_block(d, default, tid), **fmt) + "\n\n"
                           + (CHANGES_NEW.format(request=request) if request else "") + IMPLEMENT + attach, model=model)
        add_usage(use, r)
        session = r["session"] or session
        log(f"{repo} {tid}: Claude terminó ({'bien' if r['ok'] else 'con error'})")
        try:   # lo último que marcó en .agente-progreso.json, aunque no llegara a la comprobación de cada minuto
            sync_progress(d, default, tid)
        except Exception as e:
            log(f"{repo} {tid}: no he podido subir el avance de las subtareas: {e}")
        data, report = extract_json(r["text"])
        tries = int(cfg.get("max_continues") or 0)
        for attempt in range(tries):
            why = unfinished(r, data, d, cfg, session, base)
            if not why or not session:
                break
            log(f"{repo} {tid}: no ha acabado ({why[:150]}); le pido que siga ({attempt + 1}/{tries})")
            live_set(repo, tid, fase=f"sigue sola ({attempt + 1}/{tries})")
            r = run_claude(cfg, d, CONTINUE.format(why=why) + IMPLEMENT + attach, session=session, model=model)
            add_usage(use, r)
            session = r["session"] or session
            log(f"{repo} {tid}: Claude terminó ({'bien' if r['ok'] else 'con error'})")
            try:
                sync_progress(d, default, tid)
            except Exception as e:
                log(f"{repo} {tid}: no he podido subir el avance de las subtareas: {e}")
            data, report = extract_json(r["text"])
        why = unfinished(r, data, d)
        if why and tries:
            r = {**r, "ok": False}
            report = (f"Tras {tries} intentos de que siguiera sola, no ha acabado: {why}\n\n" + (report or "")).strip()
        questions = clean_questions(data.get("preguntas"))
        if r["ok"] and questions:
            return wait_for_answers(cfg, repo, d, default, base, branch, tid, title, r["session"], questions, [],
                                    report, model, use)
        finish(cfg, repo, d, default, base, branch, tid, title, r["ok"], report or "Claude terminó sin informe.",
               clean_subtasks(data.get("subtareas")), use, model, session, learned=data,
               new_tasks=(step_tasks + clean_new_tasks(data.get("tareas_nuevas")))[:3])
    except Exception as e:
        log(f"{repo} {tid}: error: {e}\n{traceback.format_exc()}")
        # Guardo la sesión y la rama: desde la ficha se puede «Reintentar donde se quedó» sin empezar de cero.
        try:
            if branch and save_branch(d, base, tid, "avance antes del fallo", branch):
                git(d, "push", "-q", "-u", "origin", branch, check=False)
        except Exception as e3:
            log(f"No he podido guardar el avance en la rama: {e3}")
        failure = (f"El agente falló: {e}" + (f"\n\nEl trabajo hecho está en la rama {branch}." if branch else ""))[:REPORT_MAX]
        try:
            commit_board(d, default, tid,
                         lambda text: {"status": "revision", "agent": "error", "agent_session": session,
                                       "agent_branch": branch, "agent_stop": None, "agent_request": None, "updated": today(),
                                       **usage_fields(text, tid, use),
                                       "agent_notes": with_history(text, tid, f"{datetime.datetime.now().strftime('%d/%m %H:%M')} · {failure}")},
                         f"Agente: {tid} falló")
        except Exception as e2:
            log(f"Tampoco he podido marcar el error en el tablero: {e2}")
        notify(cfg, f"{tid} · el agente falló", f"{repo.split('/')[1]}: {title}\n\n{e}", kind="error",
               task=(repo, tid))
    finally:
        CURRENT.task = None
        live_end(repo, tid)
        publish_live(cfg, force=True)
        git(d, "checkout", "-q", "-f", default, check=False)


def scan(cfg, wanted, skip=()):
    """Primera tarea con `agent: <wanted>`: (repo, dir, rama, id, bloque, título, campos del agente) o None."""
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
                              for k in ("agent_session", "agent_branch", "agent_model", "model", "agent_request", "pr")}
                    return repo, d, default, b["id"], block, get_field(lines, b, "title") or b["id"], fields
        except Exception as e:
            log(f"{repo}: no he podido leerlo: {e}")
    return None


def recover(cfg):
    """Al arrancar: lo que quedó «trabajando» es de una ejecución que se cortó."""
    while True:
        hit = scan(cfg, "trabajando")
        if not hit:
            return
        repo, d, default, tid = hit[:4]
        log(f"{repo} {tid}: quedó a medias de una ejecución anterior; la paso a revisión")
        commit_board(d, default, tid,
                     {"status": "revision", "agent": "error", "updated": today(),
                      "agent_notes": "El agente se cortó a mitad (se apagó el PC o se reinició el servicio). "
                                     "Si quieres reintentarla, vuelve a pasarla a «En curso»."},
                     f"Agente: {tid} se cortó")


# Pauta de modelos que el agente mantiene en el CLAUDE.md de cada repo, para que también las sesiones que abres
# a mano elijan bien. Va entre marcas: si cambia aquí, se actualiza sola; lo de fuera de las marcas no se toca.
GUIDE_START, GUIDE_END = "<!-- modelos: inicio (lo mantiene el agente del tablero) -->", "<!-- modelos: fin -->"
MODEL_GUIDE = GUIDE_START + """
## Modelos: el más barato que haga bien cada cosa

- **Haiku**: buscar y leer código, resúmenes, cambios mecánicos (textos, renombrar, formato, configuración), actualizar `.board/tasks.yaml`.
- **Sonnet** (por defecto): casi todo lo demás: funciones nuevas, bugs acotados, tests, documentación.
- **Opus**: solo cuando hace falta razonar mucho: diseño o arquitectura, bugs difíciles, refactors grandes, seguridad.
- Subagentes: pasa `model: "haiku"` para explorar o buscar, `"sonnet"` para trabajo delegado normal; no lances subagentes para lo que se resuelve con pocas llamadas.
- En una sesión interactiva no puedes cambiar tu propio modelo: si para la tarea pedida el de la sesión es claramente excesivo (Opus para algo trivial) o se queda corto, dilo en una línea al empezar (se cambia con `/model`).
- El agente del PC Linux planifica con Opus y elige el modelo de cada subtarea (campo `model` de la subtarea); un campo `model` en la tarea, puesto desde el tablero, fija uno para toda la tarea.

## Mandar una tarea al PC sin el tablero web

- Poner una tarea en `en_curso` sin el campo `agent` significa que la haces tú en esta sesión: el PC no la toca.
- Para que la haga el agente del PC: `status: en_curso` y `agent: cola` en `.board/tasks.yaml`, commit y push a la rama por defecto. Después despierta al mini PC (se apaga cuando no tiene trabajo y solo el tablero web avisa solo): `python3 <clon local de dhexen/tablero>/despertador-nas/despertar.py` (en Windows, `python`). Si no hay clon a mano, haz `git clone --depth 1 https://github.com/dhexen/tablero.git` en una carpeta temporal y lánzalo desde ahí. Si falla, dilo: la tarea esperará hasta que el mini PC se encienda por otro motivo.
""" + GUIDE_END


NOTES_START = "<!-- notas del agente: inicio (las mantiene el agente del tablero) -->"
NOTES_END = "<!-- notas del agente: fin -->"


def clean_notes(items, n=3):
    out = []
    for x in items if isinstance(items, list) else []:
        x = " ".join(str(x).split()).lstrip("-• ").strip()
        if x and len(out) < n:
            out.append(x[:300])
    return out


def with_learned_notes(text, add, remove, limit=40):
    """CLAUDE.md con la sección «Notas del agente» al día: quita las obsoletas, añade las nuevas sin repetir y se
    queda con las `limit` más recientes. Va antes de la pauta de modelos si la hay, si no al final."""
    a, b = text.find(NOTES_START), text.find(NOTES_END)
    old = [l[2:].strip() for l in text[a:b].splitlines() if l.startswith("- ")] if a >= 0 and b > a else []
    key = lambda x: re.sub(r"\W+", " ", x.lower()).strip()
    gone = {key(x) for x in remove}
    notes = [x for x in old if key(x) not in gone]
    for x in add:
        if key(x) not in {key(y) for y in notes}:
            notes.append(x)
    notes = notes[-limit:]
    if notes == old:
        return text
    section = (NOTES_START + "\n## Notas del agente\n\nLo aprendido en tareas anteriores de este repo "
               "(lo apunta el agente del tablero al acabar cada tarea; si algo está mal, bórralo sin más).\n\n"
               + "\n".join(f"- {x}" for x in notes) + "\n" + NOTES_END) if notes else ""
    if a >= 0 and b > a:
        out = text[:a] + section + text[b + len(NOTES_END):]
        return re.sub(r"\n{3,}", "\n\n", out)
    g = text.find(GUIDE_START)
    if g >= 0:
        return text[:g] + section + "\n\n" + text[g:]
    return (text.rstrip() + "\n\n" if text.strip() else "") + section + "\n"


def save_learned_notes(cfg, repo, d, base, tid, add, remove):
    """Apunta lo aprendido en el CLAUDE.md de la rama base (la que lee Claude al empezar cada tarea), con commit y
    push directos: no va en el pull request, así no choca con otras tareas del mismo repo."""
    if not cfg.get("learn") or not (add or remove):
        return []
    wt = board_worktree(d)
    for attempt in range(5):
        git(wt, "fetch", "-q", "origin")
        git(wt, "checkout", "-q", "-f", "--detach", f"origin/{base}")
        path = os.path.join(wt, "CLAUDE.md")
        text = open(path, encoding="utf-8", newline="").read() if os.path.exists(path) else ""
        out = with_learned_notes(text, add, remove, int(cfg.get("max_learned_notes") or 40))
        if out == text:
            return []
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(out)
        git(wt, "add", "CLAUDE.md")
        git(wt, "commit", "-q", "-m", f"Agente: notas aprendidas en {tid} (CLAUDE.md)")
        if git(wt, "push", "-q", "origin", f"HEAD:refs/heads/{base}", check=False).returncode == 0:
            log(f"{repo} {tid}: CLAUDE.md: {len(add)} nota(s) nueva(s), {len(remove)} quitada(s)")
            return add
        time.sleep(3)
    raise RuntimeError("no he podido subir las notas al CLAUDE.md tras varios intentos")


def with_model_guide(text):
    """CLAUDE.md con la pauta de modelos al día (la añade al final o reemplaza la que hay entre marcas)."""
    a, b = text.find(GUIDE_START), text.find(GUIDE_END)
    if a >= 0 and b > a:
        return text[:a] + MODEL_GUIDE + text[b + len(GUIDE_END):]
    return (text.rstrip() + "\n\n" if text.strip() else "") + MODEL_GUIDE + "\n"


def ensure_model_guides(cfg):
    """Deja la pauta de modelos en el CLAUDE.md de la rama por defecto de cada repo (commit y push si cambia)."""
    if not cfg.get("model_guide"):
        return
    for repo in cfg["repos"]:
        try:
            d = ensure_clone(cfg, repo)
            git(d, "fetch", "-q", "origin", timeout=120)
            default = default_branch(d)
            p = git(d, "show", f"origin/{default}:CLAUDE.md", check=False)
            text = p.stdout if p.returncode == 0 else ""
            if with_model_guide(text) == text:
                continue
            git(d, "checkout", "-q", "-f", "-B", default, f"origin/{default}")
            with open(os.path.join(d, "CLAUDE.md"), "w", encoding="utf-8") as f:
                f.write(with_model_guide(text))
            git(d, "add", "CLAUDE.md")
            git(d, "commit", "-q", "-m", "Agente: pauta de modelos en CLAUDE.md")
            p = git(d, "push", "-q", "origin", default, check=False)
            if p.returncode == 0:
                log(f"{repo}: pauta de modelos {'actualizada' if GUIDE_START in text else 'añadida'} en CLAUDE.md")
            else:   # p. ej. alguien empujó a la vez: se reintenta en el próximo arranque
                log(f"{repo}: no he podido subir la pauta de modelos: {(p.stderr or p.stdout).strip()[-300:]}")
                git(d, "checkout", "-q", "-f", "-B", default, f"origin/{default}", check=False)
        except Exception as e:
            log(f"{repo}: no he podido revisar la pauta de modelos: {e}")


UPDATE_MARK = os.path.join(os.path.dirname(CONFIG_PATH), ".reinicio-por-actualizacion")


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


def remind_pending(cfg):
    """Repite el aviso de las preguntas que siguen sin responder (cada `recordatorio_minutos`, 0 = nunca)."""
    every = float(cfg.get("recordatorio_minutos", 60) or 0) * 60
    if not every:
        return
    for (repo, tid), (last, title, qs) in list(PENDING_QUESTIONS.items()):
        if time.time() - last < every:
            continue
        try:
            d = ensure_clone(cfg, repo)
            git(d, "fetch", "-q", "origin", timeout=120)
            text = read_board(d, default_branch(d))
            lines = (text or "").replace("\r\n", "\n").split("\n")
            waiting = any(b["id"] == tid and (get_field(lines, b, "agent") or "").lower() == "esperando"
                          for b in task_blocks(lines))
        except Exception as e:
            log(f"{repo} {tid}: no he podido comprobar si sigue esperando: {e}")
            continue
        if not waiting:
            PENDING_QUESTIONS.pop((repo, tid), None)
            continue
        notify(cfg, f"{tid} · sigue esperando tu respuesta",
               f"{repo.split('/')[1]}: {title}\n\n" + "\n".join("• " + q.removeprefix("Decidir: ") for q in qs),
               kind="recordatorio", task=(repo, tid))
        PENDING_QUESTIONS[(repo, tid)] = (time.time(), title, qs)


def main():
    cfg = load_config()
    # Secretos (GH_TOKEN, CLAUDE_CODE_OAUTH_TOKEN…) para git, gh y claude: sin ellos, tras reiniciar sin
    # iniciar sesión el llavero de GNOME está cerrado y gh no puede dar credenciales a git.
    os.environ.update(secrets_env())
    if "--probar-aviso" in sys.argv:
        if not cfg.get("ntfy_topic"):
            sys.exit("No hay «ntfy_topic» en la configuración.")
        tests = [("inicio", "T-000 · el PC ha empezado", "test: Así avisa cuando una tarea arranca."),
                 ("pregunta", "T-000 · necesita tu respuesta", "test: Así avisa cuando hay preguntas.\n\n• ¿Opción A o B?"),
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
    if "--una-vez" not in sys.argv:
        ensure_model_guides(cfg)
    if "--una-vez" in sys.argv:
        try:
            hit = scan(cfg, "cola")
            if hit:
                process(cfg, *hit)
        except Exception as e:
            log(f"Error inesperado: {e}\n{traceback.format_exc()}")
        return
    threading.Thread(target=live_publisher, args=(cfg,), daemon=True).start()
    publish_live(cfg, force=True)   # al arrancar no hay nada en marcha: que el tablero no muestre tareas fantasma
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
                new = discover_repos(cfg)
                if new:
                    ensure_model_guides({**cfg, "repos": new})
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
        try:
            remind_pending(cfg)
        except Exception as e:
            log(f"Error en los recordatorios: {e}")
        mins = int(cfg.get("usage_refresh_minutes") or 0)
        if not running and mins and time.time() - USAGE_STATE["published"] > mins * 60:
            try:
                refresh_usage(cfg)
            except Exception as e:
                log(f"No he podido consultar el uso de Claude: {e}")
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
