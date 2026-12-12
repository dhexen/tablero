"""El agente de punta a punta con repos de mentira y un Claude simulado: ni red, ni GitHub, ni cuota.

    python3 -m unittest discover -s tests -p 'test_*.py'
"""
import datetime
import importlib.util
import json
import types
import os
import subprocess
import tempfile
import unittest

AGENTE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agente", "agente.py")
BOARD = """project: demo
updated: 2026-01-01
tasks:
  - id: T-001
    title: "Poner un saludo"
    description: "Que la web salude"
    status: pendiente
    agent: cola
    updated: 2026-01-01
  - id: T-002
    title: "Otra"
    status: pendiente
    updated: 2026-01-01
"""


def sh(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, encoding="utf-8").stdout


class Agente(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        t = self.t = self.tmp.name
        os.environ["TABLERO_AGENTE_CONFIG"] = os.path.join(t, "config", "config.json")
        os.environ["TABLERO_AGENTE_SIN_COLA"] = os.path.join(t, "sin-cola")
        for k in ("AUTHOR", "COMMITTER"):
            os.environ[f"GIT_{k}_NAME"], os.environ[f"GIT_{k}_EMAIL"] = "Prueba", "prueba@example.com"
        os.makedirs(os.path.join(t, "config"))
        self.remote, seed = os.path.join(t, "prueba", "demo.git"), os.path.join(t, "semilla")
        sh(t, "init", "-q", "--bare", "-b", "main", self.remote)
        sh(t, "clone", "-q", self.remote, seed)
        os.makedirs(os.path.join(seed, ".board"))
        with open(os.path.join(seed, ".board", "tasks.yaml"), "w", encoding="utf-8", newline="\n") as f:
            f.write(BOARD)
        sh(seed, "checkout", "-q", "-B", "main")
        sh(seed, "add", "-A")
        sh(seed, "commit", "-qm", "inicio")
        sh(seed, "push", "-q", "origin", "main")
        spec = importlib.util.spec_from_file_location("agente", AGENTE)
        a = self.a = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(a)
        self.cfg = {**a.DEFAULTS, "repos": ["prueba/demo"], "workdir": os.path.join(t, "w"), "open_vscode": False,
                    "clone_url": os.path.join(t, "{repo}.git").replace("\\", "/")}
        self.calls, self.notices, self.answers = [], [], []
        a.run_claude = self.claude
        a.run_codex = lambda *r, **k: self.claude(*r, engine="codex", **k)
        a.notify = lambda cfg, title, *r, **k: self.notices.append(title)
        a.publish_live = lambda *r, **k: None
        a.create_pr = lambda *r: "https://github.com/prueba/demo/pull/1"
        a.open_pr_branch = lambda pr: None
        a.log = lambda m: None

    def claude(self, cfg, d, prompt, session=None, model=None, plan=False, engine="claude"):
        self.calls.append({"engine": engine, "prompt": prompt, "session": session, "plan": plan, "model": model, "branch": sh(d, "branch", "--show-current").strip()})
        r = self.answers.pop(0) if self.answers else {}
        if r.get("escribe"):
            with open(os.path.join(d, r["escribe"]), "w") as f:
                f.write("hola")
        if r.get("durante"):
            r["durante"]()
        return {"ok": r.get("ok", True), "text": r.get("text", "Hecho."), "session": r.get("session", session or "s-1"), "cost": r.get("cost", 0),
                "tokens": 0, "out": 0, "cache": 0, "limits": None, "lost_session": r.get("lost", False),
                **({"limited": True, "resets_at": r.get("resets_at")} if r.get("limited") else {})}

    def board(self):
        return sh(self.remote, "show", "main:.board/tasks.yaml")

    def field(self, key, tid="T-001"):
        return self.a.get_field(*self.a.task_in(self.board(), tid), key)

    def put(self, tid="T-001", **fields):
        d = self.a.ensure_clone(self.cfg, "prueba/demo")
        self.a.commit_board(d, "main", tid, fields, "prueba")

    def turn(self, **answer):
        self.answers = [answer] if answer else []
        hit = self.a.scan(self.cfg, "cola")
        self.assertIsNotNone(hit, "no hay nada en cola")
        self.a.process(self.cfg, *hit)
        return self.calls[-1]

    PLAN = """Cambiaré la portada.

```subtareas
- Poner el saludo | crear saludo.txt
- Ponerlo en azul | crear azul.txt
- Probarlo
```"""

    def subtasks(self, tid="T-001"):
        return self.a.parse_subtasks(*self.a.task_in(self.board(), tid))

    def states(self):
        return [x["status"] for x in self.subtasks()]

    def approve(self):
        self.turn(text=self.PLAN, session="s-plan")
        self.put(status="en_curso", agent="cola")

    def step(self, n, **answer):
        return self.turn(**{"text": f"Paso {n} listo.\n\nSUBTAREA HECHA", "escribe": f"paso{n}.txt",
                            "session": f"s-{n}", **answer})

    def test_leer_las_subtareas_del_plan(self):
        read = lambda body, limit=10: self.a.parse_plan_steps(f"Plan\n\n```subtareas\n{body}\n```\n", limit)
        self.assertEqual(read("- Uno | a | b\n\n- Dos"),
                         [{"title": "Uno", "status": "pendiente", "notes": "a | b"}, {"title": "Dos", "status": "pendiente"}])
        self.assertIsNone(self.a.parse_plan_steps("Un plan sin bloque", 10))
        self.assertIsNone(read("- Uno\ny además otra cosa"))
        self.assertIsNone(read("- Uno\n- Dos\n- Tres", 2))

    def test_el_plan_pide_subtareas_autosuficientes_y_una_comprobacion_final(self):
        self.assertIn("Comprobar la tarea entera", self.a.PLAN)
        self.assertIn("autosuficiente", self.a.PLAN)

    def test_subtareas_de_una_en_una_en_conversaciones_nuevas(self):
        self.approve()
        self.assertEqual((self.states(), self.field("agent_subtasks")), (["pendiente"] * 3, "true"))
        c = self.step(1, cost=1)
        self.assertEqual((c["session"], c["model"], c["plan"]), (None, "sonnet", False))
        for text in ("subtarea 1 de 3: «Poner el saludo»", "crear saludo.txt", "Que la web salude"):
            self.assertIn(text, c["prompt"])
        self.assertNotIn("Cambiaré la portada.", c["prompt"])
        self.assertNotIn("El plan que aprobé", c["prompt"])
        self.assertNotIn("Es la última", c["prompt"])
        self.assertEqual(self.states(), ["hecho", "pendiente", "pendiente"])
        self.assertEqual((self.field("status"), self.field("agent"), self.field("agent_session"), self.field("pr")),
                         ("en_curso", "cola", None, None))
        c = self.step(2, cost=2)
        self.assertEqual((c["session"], c["branch"]), (None, "agente/t-001-poner-un-saludo"))
        self.assertIn("subtarea 2 de 3", c["prompt"])
        self.assertNotIn("Es la última", c["prompt"])
        c = self.step(3, cost=3)
        self.assertIn("Es la última: antes de poner SUBTAREA HECHA, comprueba la tarea entera", c["prompt"])
        self.assertIn("git diff origin/main...HEAD", c["prompt"])
        self.assertEqual((self.states(), self.field("status"), self.field("agent")), (["hecho"] * 3, "revision", "hecho"))
        self.assertTrue(self.field("pr").endswith("/pull/1"))
        self.assertIn("Hechas las 3 subtareas", self.field("agent_notes"))
        self.assertNotIn("SUBTAREA HECHA\n", self.field("agent_notes").split("Paso 1 listo.")[1])
        self.assertEqual(float(self.field("agent_cost")), 6)
        tree = sh(self.remote, "ls-tree", "--name-only", self.field("agent_branch"))
        for n in (1, 2, 3):
            self.assertIn(f"paso{n}.txt", tree)
        # Un aviso al empezar y otro al acabar, además del del plan.
        self.assertEqual(len(self.notices), 3, self.notices)
        # Pedir cambios después sigue la conversación de la última subtarea.
        self.put(status="en_curso", agent="cola", agent_request="Más grande")
        c = self.turn()
        self.assertEqual((c["session"], c["prompt"]), ("s-3", "Más grande"))

    def test_una_pregunta_para_en_esa_subtarea_y_la_respuesta_la_sigue(self):
        self.approve()
        self.step(1)
        self.step(2, text="¿Azul claro u oscuro?")
        self.assertEqual(self.states(), ["hecho", "en_curso", "pendiente"])
        self.assertEqual((self.field("status"), self.field("agent"), self.field("agent_session")),
                         ("revision", "hecho", "s-2"))
        self.assertIn("Parada en la subtarea 2/3", self.field("agent_notes"))
        self.put(status="en_curso", agent="cola", agent_request="Oscuro")
        c = self.step(2, session="s-2")
        self.assertEqual(c["session"], "s-2")
        self.assertTrue(c["prompt"].startswith("Oscuro"))
        c = self.step(3)
        self.assertIsNone(c["session"])
        self.assertIn("- Oscuro", c["prompt"])   # las respuestas llegan a las conversaciones siguientes
        self.assertEqual(self.states(), ["hecho"] * 3)

    def test_un_fallo_o_un_corte_deja_la_subtarea_en_curso(self):
        self.approve()
        self.step(1, ok=False, text="You've hit your limit")
        self.assertEqual((self.states()[0], self.field("status"), self.field("agent")), ("en_curso", "revision", "error"))
        # Reintentar donde se quedó; y si el PC se apaga a mitad, la subtarea se rehace en otra conversación.
        self.put(status="en_curso", agent="trabajando", agent_session=None)
        self.a.recover(self.cfg)
        self.put(status="en_curso", agent="cola")
        self.assertIsNone(self.step(1)["session"])
        self.assertEqual(self.states(), ["hecho", "pendiente", "pendiente"])

    def test_pararla_entre_subtareas(self):
        self.approve()
        self.step(1, durante=lambda: self.put(agent_stop="true"))
        self.assertEqual(self.states(), ["hecho", "pendiente", "pendiente"])
        self.assertEqual((self.field("status"), self.field("agent")), ("revision", "hecho"))
        self.assertIn("La has parado: quedan 2", self.field("agent_notes"))
        self.assertIsNone(self.a.scan(self.cfg, "cola"))

    def test_las_subtareas_tuyas_no_se_tocan_ni_se_ejecutan(self):
        mine = [{"title": "Decidir: color", "status": "pendiente"}]
        self.put(subtasks=mine)
        self.turn(text=self.PLAN)
        self.assertEqual(self.subtasks(), mine)
        self.assertIsNone(self.field("agent_subtasks"))
        self.assertIn("No he apuntado las subtareas", self.field("agent_notes"))
        self.put(status="en_curso", agent="cola")
        c = self.turn()
        self.assertTrue(c["prompt"].startswith(self.a.GO))
        self.assertEqual((c["session"], self.field("status")), ("s-1", "revision"))

    def test_rehacer_el_plan_cambia_o_quita_las_subtareas(self):
        self.turn(text=self.PLAN)
        self.put(agent="cola", agent_request="Solo una cosa")
        self.turn(text="```subtareas\n- Solo el saludo\n```")
        self.assertEqual([x["title"] for x in self.subtasks()], ["Solo el saludo"])
        self.put(agent="cola", agent_request="Sin dividir")
        self.turn(text="Es un cambio pequeño.")
        self.assertEqual((self.subtasks(), self.field("agent_subtasks")), ([], None))

    def test_el_modelo_de_la_tarea_manda_en_las_subtareas(self):
        self.put(model="opus")
        self.approve()
        self.assertEqual(self.step(1)["model"], "opus")

    def test_la_revision_mira_todas_las_subtareas_al_final(self):
        self.put(review="true")
        self.turn(text="```subtareas\n- Uno\n- Dos\n```")
        self.put(status="en_curso", agent="cola")
        self.step(1)
        self.assertEqual(len(self.calls), 2)   # entre subtareas no se revisa
        self.answers = [{"text": "Listo.\n**SUBTAREA HECHA**", "escribe": "dos.txt"}, {"text": "Sin problemas"}]
        self.a.process(self.cfg, *self.a.scan(self.cfg, "cola"))
        self.assertIn("Eres quien REVISA", self.calls[-1]["prompt"])
        self.assertIn("**Revisión (Sonnet)**", self.field("agent_notes"))

    def test_revision_con_sonnet(self):
        # Con la casilla marcada: tras el trabajo, otra conversación lo revisa y lo que toque se descarta.
        self.put(status="en_curso", review=True)
        self.answers = [{"text": "Hecho.", "escribe": "saludo.txt", "cost": 1},
                        {"text": "Hay problemas: falta el punto.", "escribe": "del-revisor.txt", "cost": 2}]
        self.a.process(self.cfg, *self.a.scan(self.cfg, "cola"))
        work, review = self.calls
        self.assertEqual((review["model"], review["session"]), ("sonnet", None))
        self.assertIn("Que la web salude", review["prompt"])
        self.assertNotIn("review:", work["prompt"])
        self.assertIn("**Revisión (Sonnet)**", self.field("agent_notes"))
        self.assertIn("falta el punto", self.field("agent_notes"))
        files = sh(self.remote, "ls-tree", "--name-only", self.field("agent_branch"))
        self.assertIn("saludo.txt", files)
        self.assertNotIn("del-revisor.txt", files)
        self.assertEqual((self.field("status"), self.field("agent_session")), ("revision", "s-1"))
        # Contestar sin que cambie nada no vuelve a revisar.
        self.put(agent="cola", status="en_curso", agent_request="¿Qué tal?")
        self.turn(text="Bien")
        self.assertEqual(len(self.calls), 3)

    def test_sin_casilla_no_revisa(self):
        self.put(status="en_curso")
        self.turn(escribe="saludo.txt")
        self.assertEqual(len(self.calls), 1)

    def test_de_pendiente_a_revision(self):
        # 1. Nueva, en pendiente: solo el plan. Lo que toque se descarta y no se sube ninguna rama.
        c = self.turn(text="Este es el plan", escribe="no-deberia.txt")
        self.assertTrue(c["plan"])
        self.assertIn("Que la web salude", c["prompt"])
        self.assertEqual((self.field("status"), self.field("agent")), ("pendiente", "plan"))
        self.assertIn("Este es el plan", self.field("agent_notes"))
        self.assertNotIn("agente/", sh(self.remote, "branch"))
        self.assertIsNone(self.a.scan(self.cfg, "cola"))
        # 2. Se le contesta: rehace el plan en la misma conversación.
        self.put(agent="cola", agent_request="En azul")
        c = self.turn(text="Plan en azul")
        self.assertEqual((c["plan"], c["session"]), (True, "s-1"))
        self.assertTrue(c["prompt"].startswith("En azul"))
        self.assertEqual((self.field("status"), self.field("agent_request")), ("pendiente", None))
        # 3. A «en curso»: lo hace, en su rama, y queda en revisión con su pull request.
        self.put(status="en_curso", agent="cola")
        c = self.turn(text="Saludo puesto", escribe="saludo.txt")
        self.assertEqual((c["plan"], c["session"], c["branch"]), (False, "s-1", "agente/t-001-poner-un-saludo"))
        self.assertTrue(c["prompt"].startswith(self.a.GO))
        self.assertEqual((self.field("status"), self.field("agent")), ("revision", "hecho"))
        self.assertTrue(self.field("pr").endswith("/pull/1"))
        tree = sh(self.remote, "ls-tree", "--name-only", "agente/t-001-poner-un-saludo")
        self.assertIn("saludo.txt", tree)
        self.assertNotIn("no-deberia.txt", tree)
        # 4. Peticiones nuevas: solo lo que se ha escrito, misma conversación y misma rama.
        self.put(status="en_curso", agent="cola", agent_request="Más grande")
        c = self.turn()
        self.assertEqual((c["prompt"], c["session"], c["branch"]), ("Más grande", "s-1", "agente/t-001-poner-un-saludo"))
        self.assertIn("Tú · ", self.field("agent_notes"))
        self.assertEqual(len(self.calls), 4)   # una llamada por turno: ni revisión ni reintentos

    def visto_bueno(self, *motivos):
        self.put(status="en_curso", agent="cola")
        self.turn(text="Hecho", escribe="saludo.txt")
        self.put(status="en_curso", agent="cola", agent_merge="true")
        motivos = list(motivos)
        self.a.merge_all = lambda *prs: motivos.pop(0)
        self.calls.clear()

    def test_hecho_fusiona_sin_gastar_claude_si_se_puede(self):
        self.visto_bueno(None)
        self.a.process(self.cfg, *self.a.scan(self.cfg, "cola"))
        self.assertEqual(self.calls, [])
        self.assertEqual((self.field("status"), self.field("agent_merge")), ("hecho", None))

    def test_hecho_con_conflictos_los_resuelve_y_la_cierra(self):
        self.visto_bueno("tiene conflictos.", None)
        c = self.turn(text="Resueltos")
        self.assertIn("git merge origin/main", c["prompt"])
        self.assertEqual((self.field("status"), self.field("agent_branch")), ("hecho", None))

    def test_hecho_que_sigue_sin_poder_fusionarse_queda_en_revision(self):
        self.visto_bueno("tiene conflictos.", "tiene conflictos.")
        self.turn(text="¿Con cuál me quedo?")
        self.assertEqual((self.field("status"), self.field("agent_merge")), ("revision", None))
        self.assertIn("no se ha podido fusionar", self.field("agent_notes"))

    def test_nunca_sube_marcas_de_conflicto(self):
        d = self.a.ensure_clone(self.cfg, "prueba/demo")

        def choque():
            for rama, texto in (("otra", "a"), ("agente/t-001-poner-un-saludo", "b")):
                sh(d, "checkout", "-q", "-B", rama, "origin/main") if rama == "otra" else sh(d, "checkout", "-q", rama)
                with open(os.path.join(d, "x.txt"), "w") as f:
                    f.write(texto)
                sh(d, "add", "x.txt")
                sh(d, "commit", "-qm", texto)
            subprocess.run(["git", "merge", "otra"], cwd=d, capture_output=True)
        self.put(status="en_curso")
        self.turn(durante=choque)
        self.assertEqual(sh(self.remote, "show", "agente/t-001-poner-un-saludo:x.txt").strip(), "b")

    def test_lo_hecho_en_un_worktree_acaba_en_la_rama_de_la_tarea(self):
        d = self.a.ensure_clone(self.cfg, "prueba/demo")

        def aparte():
            wt = os.path.join(d, ".worktrees", "idea")
            sh(d, "worktree", "add", "-q", wt, "-b", "idea")
            with open(os.path.join(wt, "aparte.txt"), "w") as f:
                f.write("hola")
        with open(os.path.join(d, ".git", "info", "exclude"), "a") as f:
            f.write("\n.worktrees/\n")
        self.put(status="en_curso")
        self.turn(durante=aparte)
        self.assertIn("aparte.txt", sh(self.remote, "ls-tree", "--name-only", "agente/t-001-poner-un-saludo"))
        # El worktree que ya estaba no se cuela en otra tarea.
        self.put("T-002", status="en_curso", agent="cola")
        self.turn(escribe="otra.txt")
        self.assertNotIn("aparte.txt", sh(self.remote, "ls-tree", "--name-only", "agente/t-002-otra"))

    def test_sin_plan_previo(self):
        self.put(status="en_curso")
        c = self.turn()
        self.assertFalse(c["plan"])
        self.assertIsNone(c["session"])
        self.assertIn("Que la web salude", c["prompt"])
        self.assertEqual(self.field("status"), "revision")

    def test_pasarla_a_en_curso_mientras_prepara_el_plan(self):
        self.turn(durante=lambda: self.put(status="en_curso"))
        self.assertEqual((self.field("status"), self.field("agent")), ("en_curso", "cola"))
        self.assertFalse(self.turn()["plan"])

    def test_si_claude_falla_no_se_insiste(self):
        self.turn(ok=False, text="You've hit your limit")
        self.assertEqual((self.field("status"), self.field("agent")), ("pendiente", "error"))
        self.put(status="en_curso", agent="cola")
        self.turn(ok=False, text="You've hit your limit")
        self.assertEqual((self.field("status"), self.field("agent")), ("revision", "error"))
        self.assertEqual(len(self.calls), 2)

    def test_sin_cuota_la_tarea_espera_en_la_cola(self):
        future = (datetime.datetime.now().astimezone() + datetime.timedelta(hours=2)).isoformat(timespec="seconds")
        self.turn(ok=False, limited=True, resets_at=future, text="You've hit your limit", session="s-9")
        self.assertEqual(self.field("agent"), "cola")
        self.assertEqual(self.field("agent_wait"), future)
        self.assertEqual(self.field("agent_session"), "s-9")
        self.assertIn("límite", self.field("agent_notes"))
        self.assertIsNone(self.a.scan(self.cfg, "cola"))   # hasta la renovación no se recoge
        self.assertFalse(os.path.exists(os.environ["TABLERO_AGENTE_SIN_COLA"]))   # y el PC no se apaga
        past = (datetime.datetime.now().astimezone() - datetime.timedelta(minutes=1)).isoformat(timespec="seconds")
        self.put(agent_wait=past)
        self.a.QUOTA.clear()   # (la hora ya pasó)
        self.turn()
        self.assertEqual(self.calls[-1]["session"], "s-9")
        self.assertIsNone(self.field("agent_wait"))
        self.assertEqual(self.field("agent"), "plan")

    def future(self, hours=2):
        return (datetime.datetime.now().astimezone() + datetime.timedelta(hours=hours)).isoformat(timespec="seconds")

    def both(self):
        self.cfg["engines"] = ["claude", "codex"]

    def test_sin_codex_en_engines_solo_espera(self):
        self.turn(ok=False, limited=True, resets_at=self.future(), text="límite")
        self.assertEqual([c["engine"] for c in self.calls], ["claude"])
        self.assertEqual(self.field("agent"), "cola")

    def test_relevo_a_codex_con_traspaso(self):
        self.both()
        self.turn(session="s-plan", text="Plan: cambiar la portada.")
        self.put(status="en_curso", agent="cola")
        self.answers = [{"ok": False, "limited": True, "resets_at": self.future(), "text": "límite", "session": "s-c"},
                        {"session": "s-x", "text": "Hecho por Codex.", "escribe": "a.txt"}]
        hit = self.a.scan(self.cfg, "cola")
        self.a.process(self.cfg, *hit)
        self.assertEqual([c["engine"] for c in self.calls[-2:]], ["claude", "codex"])
        c = self.calls[-1]
        self.assertIsNone(c["session"])
        self.assertIn("Traspaso", c["prompt"])
        self.assertIn("Plan: cambiar la portada.", c["prompt"])
        self.assertEqual((self.field("agent_engine"), self.field("agent_session")), ("codex", "s-x"))
        self.assertTrue(self.field("agent_model").startswith("codex"))
        self.assertIn(self.field("agent"), ("hecho", "cola", "revision"))
        self.assertEqual(self.field("status"), "revision")

    def test_con_la_cuota_de_claude_gastada_las_demas_tareas_van_a_codex(self):
        self.both()
        self.a.QUOTA["claude"] = self.future()
        self.turn()
        self.assertEqual([c["engine"] for c in self.calls], ["codex"])
        self.assertIsNone(self.calls[0]["session"])
        self.assertEqual(self.field("agent_engine"), "codex")

    def test_la_conversacion_sigue_con_su_herramienta(self):
        self.both()
        self.a.QUOTA["claude"] = self.future()
        self.turn(session="s-cx")
        self.a.QUOTA.clear()   # Claude vuelve, pero la conversación es de Codex
        self.put(agent="cola", agent_request="¿y ahora?")
        c = self.turn()
        self.assertEqual((c["engine"], c["session"]), ("codex", "s-cx"))

    def test_el_modelo_fijado_no_cambia_de_herramienta(self):
        self.both()
        self.put(model="sonnet")
        until = self.future()
        self.turn(ok=False, limited=True, resets_at=until, text="límite")
        self.assertEqual([c["engine"] for c in self.calls], ["claude"])
        self.assertEqual((self.field("agent"), self.field("agent_wait")), ("cola", until))
        self.put(model="codex/gpt-x", agent_wait=None)
        self.a.QUOTA.clear()
        self.turn()
        self.assertEqual((self.calls[-1]["engine"], self.calls[-1]["model"]), ("codex", "codex/gpt-x"))

    def test_si_las_dos_se_agotan_espera_a_la_mas_proxima(self):
        self.both()
        soon, late = self.future(1), self.future(5)
        self.answers = [{"ok": False, "limited": True, "resets_at": late, "text": "límite"},
                        {"ok": False, "limited": True, "resets_at": soon, "text": "límite"}]
        self.a.process(self.cfg, *self.a.scan(self.cfg, "cola"))
        self.assertEqual([c["engine"] for c in self.calls], ["claude", "codex"])
        self.assertEqual((self.field("agent"), self.field("agent_wait")), ("cola", soon))
        self.assertIn("Claude y Codex", self.field("agent_notes"))

    def test_la_revision_usa_la_herramienta_con_cuota(self):
        self.both()
        self.a.QUOTA["claude"] = self.future()
        r = self.a.run_fresh(self.cfg, self.a.ensure_clone(self.cfg, "prueba/demo"), "revisa", "sonnet")
        self.assertTrue(r["ok"])
        self.assertEqual(self.calls[-1]["engine"], "codex")

    def test_reconocer_la_cuota_agotada_de_claude(self):
        ev = lambda status, at=1893456000: {"type": "rate_limit_event", "rate_limit_info": {"status": status, "resetsAt": at}}
        lim = self.a.limit_info
        ok, at = lim([ev("rejected")], {"is_error": True}, "")
        self.assertTrue(ok)
        self.assertTrue(at.startswith("2030-01-01"))
        self.assertEqual(lim([], {"is_error": True}, "You've hit your limit · resets 3pm"), (True, None))
        self.assertEqual(lim([ev("allowed")], {"is_error": False}, "Hecho."), (False, None))
        self.assertEqual(lim([ev("rejected"), ev("allowed")], {"is_error": True}, "otro fallo"), (False, None))
        self.assertEqual(lim([], {"is_error": False}, "Explico qué es «hit your limit» en una API"), (False, None))

    def test_run_claude_devuelve_limited(self):
        import importlib.util as iu
        spec = iu.spec_from_file_location("agente2", AGENTE)
        m = iu.module_from_spec(spec)
        spec.loader.exec_module(m)
        out = "\n".join(json.dumps(e) for e in [
            {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": 1893456000}},
            {"type": "result", "is_error": True, "result": "You've hit your limit", "session_id": "s-3"}])
        m.run_until_result = lambda *a, **k: m.ClaudeRun(out, "", 1)
        m.claude_env = lambda cfg: {}
        r = m.run_claude({**m.DEFAULTS, "claude": "claude", "workdir": self.t}, self.t, "hola")
        self.assertTrue(r["limited"])
        self.assertFalse(r["ok"])
        self.assertEqual(r["session"], "s-3")
        self.assertTrue(r["resets_at"].startswith("2030-01-01"))

    def _codex(self, fixture, code=0):
        """Un `codex` simulado: guarda sus argumentos y escribe la salida real guardada en tests/fixtures."""
        import stat
        b = os.path.join(self.t, "bin")
        os.makedirs(b, exist_ok=True)
        fx = os.path.join(os.path.dirname(AGENTE), "..", "tests", "fixtures", fixture)
        exe = os.path.join(b, "codex")
        with open(exe, "w") as f:
            f.write(f"#!/bin/sh\nprintf '%s\\n' \"$@\" > {b}/args\ncat {fx}\nexit {code}\n")
        os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)
        spec = importlib.util.spec_from_file_location("agente3", AGENTE)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        m.claude_env = lambda cfg: {"PATH": os.environ["PATH"]}
        os.environ["CODEX_HOME"] = os.path.join(self.t, "nada")
        return m, {**m.DEFAULTS, "codex": exe, "workdir": self.t}, b

    def test_run_codex_sesion_nueva_en_modo_plan(self):
        m, cfg, b = self._codex("codex_exec_nueva.jsonl")
        r = m.run_codex(cfg, self.t, "haz el plan", model="sonnet", plan=True)
        self.assertTrue(r["ok"])
        self.assertEqual(r["session"], "01a26b61-434b-75e3-97c4-06698c953cbd")
        self.assertTrue(r["text"].rstrip().endswith("SUBTAREA HECHA"))
        self.assertEqual((r["tokens"], r["out"], r["cache"], r["cost"]), (24097, 98, 21248, 0.0))
        args = open(os.path.join(b, "args")).read().split("\n")
        self.assertEqual(args[args.index("-s") + 1], "read-only")
        self.assertIn('approval_policy="never"', args)
        self.assertEqual(args[args.index("-m") + 1], "gpt-5.6-terra")
        self.assertLess(args.index("-s"), args.index("exec") + 4)
        self.assertEqual(args[-2], "haz el plan")

    def test_run_codex_trabaja_y_sigue_la_sesion(self):
        m, cfg, b = self._codex("codex_exec_resume.jsonl")
        r = m.run_codex(cfg, self.t, "sigue", session="01a26b61-434b-75e3-97c4-06698c953cbd")
        self.assertTrue(r["ok"])
        args = open(os.path.join(b, "args")).read().split("\n")
        self.assertEqual(args[args.index("exec") + 1], "resume")
        self.assertNotIn("-s", args)
        self.assertIn('sandbox_mode="workspace-write"', args)
        self.assertNotIn("-m", args)
        self.assertEqual(args[-3:-1], ["01a26b61-434b-75e3-97c4-06698c953cbd", "sigue"])

    def test_run_codex_cuota_agotada(self):
        m, cfg, b = self._codex("codex_exec_limite.jsonl", code=1)
        r = m.run_codex(cfg, self.t, "hola")
        self.assertFalse(r["ok"])
        self.assertTrue(r["limited"])
        self.assertRegex(r["resets_at"], r"T15:42:00")

    def test_run_codex_sin_turno_es_un_fallo(self):
        m, cfg, b = self._codex("README.md", code=1)
        r = m.run_codex(cfg, self.t, "hola")
        self.assertFalse(r["ok"])
        self.assertFalse(r.get("limited"))

    def test_modelos_y_limites_de_codex(self):
        m, cfg, b = self._codex("codex_exec_nueva.jsonl")
        self.assertEqual(m.codex_model(cfg, "opus"), "gpt-5.6-sol")
        self.assertEqual(m.codex_model(cfg, "codex/otro"), "otro")
        self.assertIsNone(m.codex_model(cfg, None))
        d = os.path.join(self.t, "nada", "sessions", "2026", "12", "12")
        os.makedirs(d)
        fx = os.path.join(os.path.dirname(AGENTE), "..", "tests", "fixtures", "codex_rate_limits.json")
        with open(os.path.join(d, "rollout-x-abc.jsonl"), "w") as f:
            f.write(json.dumps({"payload": {"type": "token_count", "rate_limits": json.load(open(fx))}}) + "\n")
        lim = m.codex_limits("abc")
        self.assertEqual(lim["five_hour"]["window_minutes"], 300)
        self.assertEqual(lim["seven_day"]["resetsAt"], 1797701738)
        self.assertEqual(lim["five_hour"]["utilization"], 0.0)

    def test_uso_de_la_suscripcion_de_codex(self):
        m = self.a
        home = os.path.join(self.t, "codex")
        cfg = {"codex_home": home}
        self.assertIsNone(m.codex_usage(cfg))   # sin carpeta

        def rollout(name, lines, mtime):
            d = os.path.join(home, "sessions", "2026", "12", "12")
            os.makedirs(d, exist_ok=True)
            f = os.path.join(d, name)
            with open(f, "w") as fh:
                for x in lines:
                    fh.write((x if isinstance(x, str) else json.dumps(x)) + "\n")
            os.utime(f, (mtime, mtime))

        def ev(p, s, plan="plus"):
            return {"payload": {"type": "token_count", "rate_limits": {
                "primary": p, "secondary": s, "plan_type": plan}}}

        w5 = lambda u: {"used_percent": u, "window_minutes": 300, "resets_at": 111}
        w7 = lambda u: {"used_percent": u, "window_minutes": 10080, "resets_at": 222}
        rollout("rollout-viejo.jsonl", [ev(w5(90.0), w7(90.0))], 1000)
        rollout("rollout-nuevo.jsonl", ["basura", ev(w5(10.0), w7(20.0)), ev(w5(50.0), w7(25.0))], 2000)
        u = m.codex_usage(cfg)
        self.assertEqual(u["five_hour"], {"utilization": 0.5, "resetsAt": 111})
        self.assertEqual(u["seven_day"], {"utilization": 0.25, "resetsAt": 222})
        self.assertEqual(u["plan"], "plus")
        self.assertTrue(u["updated"])
        # las ventanas se asignan por minutos, no por primary/secondary
        rollout("rollout-vuelta.jsonl", [ev(w7(30.0), w5(40.0))], 3000)
        u = m.codex_usage(cfg)
        self.assertEqual(u["five_hour"]["utilization"], 0.4)
        self.assertEqual(u["seven_day"]["utilization"], 0.3)
        # formato raro o vacío: None
        rollout("rollout-raro.jsonl", [ev({"used_percent": "x", "window_minutes": 5}, None)], 4000)
        self.assertIsNone(m.codex_usage(cfg))
        rollout("rollout-vacio.jsonl", [], 5000)
        self.assertIsNone(m.codex_usage(cfg))

    def test_publish_live_mete_openai_en_uso_json(self):
        spec = importlib.util.spec_from_file_location("agente_real", AGENTE)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        blobs = []

        def run(args, **k):
            if "hash-object" in args:
                blobs.append(json.loads(k["input"]))
            return types.SimpleNamespace(stdout="x\n", returncode=0)
        m.run, m.log = run, lambda s: None
        cfg = {**self.cfg, "usage_repo": "x/tablero"}
        w = {"utilization": 0.5, "resetsAt": 111}
        m.publish_openai_usage(cfg, {"five_hour": w, "plan": "plus", "updated": "hoy"})
        uso = [b for b in blobs if "openai" in b]
        self.assertEqual(len(uso), 1)
        self.assertEqual(uso[0]["openai"]["five_hour"], w)
        self.assertNotIn("five_hour", uso[0])   # las claves de Claude no cambian
        blobs.clear()
        m.publish_usage(cfg, {"five_hour": {"utilization": 0.1, "resetsAt": 2}})
        uso = [b for b in blobs if "five_hour" in b][0]
        self.assertEqual(uso["five_hour"]["utilization"], 0.1)
        self.assertEqual(uso["openai"]["plan"], "plus")

    def test_uso_de_claude_y_codex_por_separado(self):
        m, cfg, b = self._codex("codex_exec_nueva.jsonl")
        cfg["usage_repo"] = "x/tablero"
        m.publish_live = lambda cfg, force=False: None
        w = {"utilization": 0.3, "resetsAt": 1}
        m.publish_usage(cfg, {"five_hour": w})
        m.publish_usage(cfg, {"five_hour": {**w, "utilization": 0.1}, "seven_day": w}, "codex")
        self.assertEqual(m.LIVE["limits"], {"five_hour": w})
        self.assertEqual(m.LIVE["limits_codex"]["five_hour"]["utilization"], 0.1)
        self.assertIn("seven_day", m.LIVE["limits_codex"])

    def test_conversacion_perdida(self):
        self.turn()
        self.put(status="en_curso", agent="cola", agent_request="Venga")
        self.answers = [{"ok": False, "lost": True}, {}]
        self.a.process(self.cfg, *self.a.scan(self.cfg, "cola"))
        self.assertIsNone(self.calls[-1]["session"])
        self.assertIn("Que la web salude", self.calls[-1]["prompt"])
        self.assertIn("Venga", self.calls[-1]["prompt"])
        self.assertEqual(self.field("status"), "revision")

    def test_lo_que_esta_en_curso_va_antes_que_los_planes(self):
        self.put("T-002", status="en_curso", agent="cola")
        self.assertEqual(self.a.scan(self.cfg, "cola")[3], "T-002")
        self.assertFalse(os.path.exists(os.environ["TABLERO_AGENTE_SIN_COLA"]))   # hay cola: el mini PC no se apaga

    def test_corte_a_medias(self):
        self.put(agent="trabajando")
        self.put("T-002", agent="trabajando", status="en_curso")
        self.a.recover(self.cfg)
        self.assertEqual((self.field("status"), self.field("agent")), ("pendiente", "error"))
        self.assertEqual((self.field("status", "T-002"), self.field("agent", "T-002")), ("revision", "error"))

    def test_el_gasto_de_una_conversacion_no_se_cuenta_dos_veces(self):
        self.turn(cost=1.0)
        self.put(status="en_curso", agent="cola")
        self.turn(cost=1.5)   # Claude informa del acumulado de la conversación
        self.assertEqual(float(self.field("agent_cost")), 1.5)


if __name__ == "__main__":
    unittest.main()
