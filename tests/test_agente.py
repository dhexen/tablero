"""El agente de punta a punta con repos de mentira y un Claude simulado: ni red, ni GitHub, ni cuota.

    python3 -m unittest discover -s tests -p 'test_*.py'
"""
import importlib.util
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
        a.notify = lambda cfg, title, *r, **k: self.notices.append(title)
        a.publish_live = lambda *r, **k: None
        a.create_pr = lambda *r: "https://github.com/prueba/demo/pull/1"
        a.open_pr_branch = lambda pr: None
        a.log = lambda m: None

    def claude(self, cfg, d, prompt, session=None, model=None, plan=False):
        self.calls.append({"prompt": prompt, "session": session, "plan": plan, "model": model, "branch": sh(d, "branch", "--show-current").strip()})
        r = self.answers.pop(0) if self.answers else {}
        if r.get("escribe"):
            with open(os.path.join(d, r["escribe"]), "w") as f:
                f.write("hola")
        if r.get("durante"):
            r["durante"]()
        return {"ok": r.get("ok", True), "text": r.get("text", "Hecho."), "session": "s-1", "cost": r.get("cost", 0),
                "tokens": 0, "out": 0, "cache": 0, "limits": None, "lost_session": r.get("lost", False)}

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
