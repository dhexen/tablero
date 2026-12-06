#!/usr/bin/env python3
"""Protege las ramas principales de tus repos para que nadie (ni el agente, ni tú por error, ni quien
robe un token) pueda reescribirlas con force-push ni borrarlas.

Uso:
  python3 proteger-ramas.py                 repos y ramas base de ~/.config/tablero-agente/config.json
  python3 proteger-ramas.py dhexen/tablero  solo esos repos
  python3 proteger-ramas.py --probar …      dice qué haría sin cambiar nada

Necesita `gh` con sesión de una cuenta ADMINISTRADORA de los repos («gh auth login»). A propósito no usa
GH_TOKEN: el token del agente no debería tener permiso de administración (ver README).
Solo activa «sin force-push» y «sin borrado» (más «también para administradores»): no exige pull requests
ni revisiones, así que el agente y el tablero siguen pudiendo hacer push normal a la rama principal.
Si una rama ya tiene protección con otras reglas, no la toca: te dice qué falta.
En repos privados, GitHub solo permite proteger ramas con GitHub Pro (o en organizaciones de pago).
"""
import json
import os
import subprocess
import sys

CONFIG_PATH = os.path.expanduser(os.environ.get("TABLERO_AGENTE_CONFIG", "~/.config/tablero-agente/config.json"))
ENV = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}
PROTECTION = {"required_status_checks": None, "enforce_admins": True, "required_pull_request_reviews": None,
              "restrictions": None, "allow_force_pushes": False, "allow_deletions": False}


def gh_api(path, method="GET", body=None):
    """Devuelve (código HTTP, datos)."""
    args = ["gh", "api", "-i", "-X", method, "-H", "Accept: application/vnd.github+json", path]
    if body is not None:
        args += ["--input", "-"]
    p = subprocess.run(args, input=json.dumps(body) if body is not None else None, text=True,
                       capture_output=True, env=ENV)
    head, _, data = p.stdout.replace("\r\n", "\n").partition("\n\n")
    try:
        status = int(head.split()[1])
    except (IndexError, ValueError):
        return 0, {"message": (p.stderr or p.stdout).strip()[-300:]}
    try:
        return status, json.loads(data) if data.strip() else {}
    except ValueError:
        return status, {"message": data.strip()[-300:]}


def targets(argv):
    repos = [a for a in argv if "/" in a]
    bases = {}
    if not repos:
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                cfg = json.load(f)
        except FileNotFoundError:
            sys.exit(f"No existe {CONFIG_PATH}: pasa los repos como argumentos (usuario/repo …).")
        repos, bases = cfg.get("repos") or [], cfg.get("bases") or {}
    return repos, bases


def protect(repo, branch, dry):
    name = f"{repo} · {branch}"
    status, data = gh_api(f"repos/{repo}/branches/{branch}/protection")
    if status == 200:
        missing = [label for key, label in (("allow_force_pushes", "sin force-push"), ("allow_deletions", "sin borrado"))
                   if (data.get(key) or {}).get("enabled")]
        if not missing:
            return f"  OK     {name}: ya protegida"
        return (f"  REVISA {name}: tiene protección con otras reglas y no la toco; en GitHub › Settings › Branches "
                f"activa: {', '.join(missing)}")
    message = str(data.get("message", ""))
    if "upgrade" in message.lower():
        return f"  NO     {name}: repo privado; GitHub solo deja proteger sus ramas con GitHub Pro"
    if status == 403:
        return f"  NO     {name}: sin permiso para ver o cambiar la protección ({message[:120]})"
    if status != 404:
        return f"  FALLA  {name}: {status} {data.get('message', '')[:160]}"
    if dry:
        return f"  …      {name}: la protegería (sin force-push ni borrado)"
    status, data = gh_api(f"repos/{repo}/branches/{branch}/protection", "PUT", PROTECTION)
    if status == 200:
        return f"  HECHO  {name}: protegida (sin force-push ni borrado, también para administradores)"
    return f"  FALLA  {name}: {status} {data.get('message', '')[:160]}"


def main():
    argv = sys.argv[1:]
    dry = "--probar" in argv
    repos, bases = targets(argv)
    status, me = gh_api("user")
    if status != 200:
        sys.exit("gh no tiene una sesión válida: ejecuta «gh auth login» con tu cuenta (administradora de los repos).")
    print(f"Cuenta de gh: {me.get('login')}" + (" (modo prueba: no cambio nada)" if dry else ""))
    for repo in repos:
        status, info = gh_api(f"repos/{repo}")
        if status != 200:
            print(f"  FALLA  {repo}: {status} {info.get('message', '')[:160]}")
            continue
        if not (info.get("permissions") or {}).get("admin"):
            print(f"  NO     {repo}: esta sesión de gh no es administradora del repo")
            continue
        branches = [info["default_branch"]] + [b for b in [bases.get(repo)] if b and b != info["default_branch"]]
        visibility = "privado" if info.get("private") else "público"
        print(f"{repo} ({visibility})")
        for branch in branches:
            print(protect(repo, branch, dry))


if __name__ == "__main__":
    main()
