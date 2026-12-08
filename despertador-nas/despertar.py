#!/usr/bin/env python3
"""Avisa al despertador del NAS de que hay tareas en cola para el mini PC.

El tablero web lo hace solo al guardar una tarea con `agent: cola`. Si la cola la escribe otra cosa (una sesión de
Claude, un `git push` a mano), hay que lanzar esto después del push: apunta la hora en despertar.json de la rama
«despertar» de dhexen/tablero, igual que el tablero. El NAS la lee cada 3 min y enciende el mini PC por Wake-on-LAN.

Solo usa git con tus credenciales de siempre (no necesita token aparte) y la biblioteca estándar de Python:

    python3 despertador-nas/despertar.py            # o: python despertar.py en Windows

La rama es pública: solo lleva la hora, nada del repo ni de la tarea.
"""
import datetime
import json
import os
import subprocess
import sys
import tempfile
import time

REPO = os.environ.get("TABLERO_REPO", "https://github.com/dhexen/tablero.git")
BRANCH, FILE = "despertar", "despertar.json"


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})


def main():
    with tempfile.TemporaryDirectory(prefix="despertar-") as d:
        for attempt in range(4):
            if attempt:
                time.sleep(3)
            subprocess.run(["git", "init", "-q", d], capture_output=True)
            p = git(d, "fetch", "-q", "--depth", "1", REPO, BRANCH)
            if p.returncode:
                print("No he podido leer la rama despertar:", (p.stderr or p.stdout).strip()[-300:], file=sys.stderr)
                continue
            git(d, "checkout", "-q", "-f", "-B", BRANCH, "FETCH_HEAD")
            now = datetime.datetime.now(datetime.timezone.utc)
            data = {"ts": int(now.timestamp()), "at": now.strftime("%Y-%m-%dT%H:%M:%SZ")}
            with open(os.path.join(d, FILE), "w", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(data, indent=1) + "\n")
            git(d, "add", FILE)
            # Autor genérico: la rama es pública y no hace falta saber quién avisó.
            p = git(d, "-c", "user.name=tablero", "-c", "user.email=tablero@users.noreply.github.com",
                    "commit", "-q", "-m", "Hay tareas en cola para el PC")
            if p.returncode:
                print("No he podido hacer el commit:", (p.stderr or p.stdout).strip()[-300:], file=sys.stderr)
                return 1
            p = git(d, "push", "-q", REPO, f"HEAD:refs/heads/{BRANCH}")
            if p.returncode == 0:
                print(f"Aviso enviado ({data['at']}): el NAS encenderá el mini PC en unos 3 minutos si está apagado.")
                return 0
            print("El push se rechazó, reintento:", (p.stderr or p.stdout).strip()[-200:], file=sys.stderr)
    print("No he podido avisar al despertador. Alternativa: guarda la tarea desde el tablero web.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
