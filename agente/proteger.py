#!/usr/bin/env python3
"""Revisa (y opcionalmente refuerza) la seguridad de los repos del agente.

  python3 agente/proteger.py            solo informa: visibilidad, colaboradores y protección de la rama principal
  python3 agente/proteger.py --aplicar  además prohíbe force-push y borrado de la rama principal

Ejecútalo con TU sesión de gh (gh auth login) o con PROTEGER_TOKEN=<token con administración>, no con el token del agente:
el token del agente no debería poder cambiar estos ajustes. Los pushes normales siguen funcionando, así que el
agente puede seguir actualizando .board/tasks.yaml. En repos privados con cuenta gratuita GitHub no ofrece
protección de ramas: el script lo dirá y habrá que confiar en el token limitado (ver README, «Seguridad»).
"""
import json
import os
import subprocess
import sys

CONFIG = os.path.expanduser(os.environ.get("TABLERO_AGENTE_CONFIG", "~/.config/tablero-agente/config.json"))
PROTECCION = {
    "required_status_checks": None, "enforce_admins": False, "required_pull_request_reviews": None,
    "restrictions": None, "allow_force_pushes": False, "allow_deletions": False,
}


def gh(*args, body=None):
    # Nunca el token del agente: la sesión de gh del usuario o, si se da, PROTEGER_TOKEN (token con administración).
    env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}
    if os.environ.get("PROTEGER_TOKEN"):
        env["GH_TOKEN"] = os.environ["PROTEGER_TOKEN"]
    p = subprocess.run(["gh", "api", *args] + (["--input", "-"] if body is not None else []), text=True,
                       capture_output=True, env=env, input=json.dumps(body) if body is not None else None)
    try:
        data = json.loads(p.stdout) if p.stdout.strip() else {}
    except ValueError:
        data = {}
    return p.returncode == 0, data, (data.get("message") if isinstance(data, dict) else None) or p.stderr.strip()


def main():
    aplicar = "--aplicar" in sys.argv
    with open(CONFIG, encoding="utf-8") as f:
        repos = json.load(f).get("repos", [])
    ok, me, err = gh("user")
    if not ok:
        sys.exit(f"gh no tiene sesión ({err}). Ejecuta «gh auth login» con tu cuenta.")
    yo = me["login"]
    problemas = 0
    for repo in repos:
        print(f"\n{repo}")
        ok, info, err = gh(f"repos/{repo}")
        if not ok:
            print(f"  no puedo leerlo: {err}")
            problemas += 1
            continue
        rama = info["default_branch"]
        print(f"  {'PÚBLICO' if not info['private'] else 'privado'}"
              + ("  ← cualquiera puede leer .board/tasks.yaml" if not info["private"] else ""))
        ok, cols, err = gh(f"repos/{repo}/collaborators", "--paginate")
        otros = [c["login"] for c in cols if c["login"] != yo] if ok and isinstance(cols, list) else []
        if not ok:
            print(f"  colaboradores: no puedo listarlos ({err})")
        elif otros:
            problemas += 1
            print(f"  ATENCIÓN, otras personas con acceso de escritura/lectura: {', '.join(otros)}")
            print("  (quien pueda escribir en la rama principal puede poner tareas en cola y el agente las ejecutará)")
        else:
            print("  colaboradores: solo tú")
        ok, prot, err = gh(f"repos/{repo}/branches/{rama}/protection")
        if ok and not prot.get("allow_force_pushes", {}).get("enabled") and not prot.get("allow_deletions", {}).get("enabled"):
            print(f"  {rama}: protegida (sin force-push ni borrado)")
            continue
        print(f"  {rama}: SIN protección contra force-push y borrado" if not ok else f"  {rama}: protección incompleta")
        problemas += 1
        if aplicar:
            ok, _, err = gh("-X", "PUT", f"repos/{repo}/branches/{rama}/protection", body=PROTECCION)
            print("  → protegida" if ok else f"  → no se ha podido: {err}")
    print("\nTodo en orden." if not problemas else f"\n{problemas} cosas por revisar."
          + ("" if aplicar else " Con --aplicar se protegen las ramas."))


if __name__ == "__main__":
    main()
