// El tablero en un navegador de verdad, con un GitHub simulado en memoria: ninguna petición sale a internet, así que
// no se toca ningún repo, no se lanza el agente y no hace falta token.
import { test, before, after, beforeEach } from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { readFileSync } from "node:fs";
import puppeteer from "puppeteer-core";

const YAML = readFileSync(new URL("./node_modules/js-yaml/dist/js-yaml.min.js", import.meta.url));
const HTML = readFileSync(new URL("../index.html", import.meta.url));
const REPO = "prueba/demo";
const BOARD = `project: demo
updated: 2026-01-01
tasks:
  - id: T-001
    title: "Con pull request"
    status: revision
    updated: 2026-01-01
    pr: https://github.com/${REPO}/pull/7
  - id: T-002
    title: "Sin empezar"
    status: pendiente
    updated: 2026-01-01
  - id: T-003
    title: "Con dos pull requests"
    status: revision
    updated: 2026-01-01
    pr: https://github.com/${REPO}/pull/7
    pr_otros: https://github.com/prueba/otro/pull/9
`;
const b64 = (s) => Buffer.from(s, "utf8").toString("base64");
let server, browser, page, errors, G;

function github(method, path, body) {
  const ok = (data, status = 200) => ({ status, body: typeof data === "string" ? data : JSON.stringify(data) });
  if (path === `/repos/${REPO}/contents/.board/tasks.yaml`) {
    if (method === "PUT") { G.board = Buffer.from(body.content, "base64").toString("utf8"); return ok({}); }
    return (raw) => ok(raw ? G.board : { sha: "a", content: b64(G.board) });
  }
  const m = /^\/repos\/([^/]+\/[^/]+)\/pulls\/(\d+)(\/merge)?$/.exec(path);
  if (m) {
    if (m[3]) { G.merged.push(`${m[1]}#${m[2]}`); return ok({ merged: true }); }
    const states = G.states[`${m[1]}#${m[2]}`] || ["clean"];
    const st = states.length > 1 ? states.shift() : states[0];
    return ok({ state: "open", merged: false, draft: false, mergeable: st === "unknown" ? null : st !== "dirty", mergeable_state: st, head: { ref: "agente/x", sha: "abc", repo: { full_name: m[1] } }, base: { ref: "main" } });
  }
  if (/^\/repos\/[^/]+\/[^/]+\/actions\/runs/.test(path)) return G.runs ? ok({ workflow_runs: G.runs }) : ok({}, 403);
  return ok({}, 404);
}

before(async () => {
  server = createServer((_, res) => { res.setHeader("Content-Type", "text/html; charset=utf-8"); res.end(HTML); });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  browser = await puppeteer.launch({ executablePath: process.env.CHROME_PATH || "/usr/bin/google-chrome", headless: true, args: ["--no-sandbox"] });
});
after(async () => { await browser?.close(); server?.close(); });

beforeEach(async () => {
  G = { board: BOARD, merged: [], states: {}, runs: null };
  errors = [];
  await page?.close();
  page = await browser.newPage();
  page.on("pageerror", (e) => errors.push(e.message));
  const origin = `http://127.0.0.1:${server.address().port}`;
  await page.setRequestInterception(true);
  page.on("request", (q) => {
    const u = new URL(q.url());
    const cors = { "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "*", "Access-Control-Allow-Methods": "*" };
    if (u.origin === origin || u.protocol === "data:" || u.protocol === "blob:") return q.continue();
    if (/js-yaml/.test(u.pathname)) return q.respond({ contentType: "text/javascript", body: YAML });
    if (u.hostname !== "api.github.com") return q.abort();
    if (q.method() === "OPTIONS") return q.respond({ status: 204, headers: cors });
    let r = github(q.method(), decodeURIComponent(u.pathname), q.postData() ? JSON.parse(q.postData()) : null);
    if (typeof r === "function") r = r(/raw/.test(q.headers().accept || ""));
    q.respond({ status: r.status, headers: cors, contentType: "application/json", body: r.body });
  });
  await page.goto(origin, { waitUntil: "domcontentloaded" });
  await page.evaluate((r) => localStorage.setItem(LS_KEY, JSON.stringify({ token: "falso", repos: [r] })), REPO);
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => state.projects.some((p) => p.tasks.length === 3));
});

const move = (id, to = "hecho") => page.evaluate((r, i, t) => doMove(r, i, t), REPO, id, to);
const dialog = () => page.evaluate(() => (document.getElementById("task-dlg").open ? document.getElementById("task-body").innerText : ""));
const press = (label) => page.evaluate((l) => { const b = [...document.querySelectorAll("#task-body button")].find((x) => x.textContent === l); if (!b) throw new Error("No está el botón «" + l + "»"); b.click(); }, label);
const status = (id) => new RegExp(`id: ${id}\\n[\\s\\S]*?status: (\\w+)`).exec(G.board)[1];
const until = async (fn, what) => { for (let i = 0; i < 100; i++) { if (await fn()) return; await new Promise((r) => setTimeout(r, 50)); } assert.fail(`No ha pasado: ${what}`); };

test("enseña las tareas sin errores de JavaScript", async () => {
  const text = await page.evaluate(() => document.body.innerText);
  assert.match(text, /Con pull request/); assert.match(text, /Sin empezar/);
  assert.deepEqual(errors, []);
});
test("crear una tarea la guarda en el repo", async () => {
  await page.click("#btn-new");
  await page.select("#new-repo", REPO);
  await page.type("#new-title", "Tarea de prueba");
  await page.click("#new-save");
  await until(() => /Tarea de prueba/.test(G.board), "tarea guardada");
  assert.match(G.board, /id: T-004/); assert.equal(status("T-001"), "revision");
  assert.deepEqual(errors, []);
});
test("pasar a En curso la pone en cola para el PC", async () => {
  await move("T-002", "en_curso");
  assert.equal(status("T-002"), "en_curso"); assert.match(G.board, /agent: cola/);
});
test("comprobaciones en verde: fusiona y pasa a Hecho", async () => {
  await move("T-001");
  assert.deepEqual(G.merged, [`${REPO}#7`]); assert.equal(status("T-001"), "hecho");
});
test("comprobaciones en rojo: no fusiona ni mueve, y dice cuál", async () => {
  G.states[`${REPO}#7`] = ["unstable"]; G.runs = [{ name: "Comprobar", status: "completed", conclusion: "failure" }];
  await move("T-001");
  assert.deepEqual(G.merged, []); assert.equal(status("T-001"), "revision");
  const d = await dialog(); assert.match(d, /Han fallado/); assert.match(d, /Comprobar/); assert.match(d, /Que el PC lo arregle/);
});
test("en rojo, «Fusionar de todas formas» fusiona", async () => {
  G.states[`${REPO}#7`] = ["unstable"];
  await move("T-001"); await press("Fusionar de todas formas");
  await until(() => status("T-001") === "hecho", "en Hecho"); assert.deepEqual(G.merged, [`${REPO}#7`]);
});
test("en rojo, «Que el PC lo arregle» la devuelve a la cola sin fusionar", async () => {
  G.states[`${REPO}#7`] = ["unstable"]; G.runs = [{ name: "Comprobar", status: "completed", conclusion: "failure" }];
  await move("T-001"); await press("Que el PC lo arregle");
  await until(() => /agent: cola/.test(G.board), "en cola"); assert.equal(status("T-001"), "en_curso");
  assert.match(G.board, /agent_request/); assert.deepEqual(G.merged, []);
});
test("sin acabar: no fusiona; al acabar bien, «Volver a intentarlo» sí", async () => {
  G.states[`${REPO}#7`] = ["unstable"]; G.runs = [{ name: "Comprobar", status: "in_progress", conclusion: null }];
  await move("T-001");
  const d = await dialog(); assert.match(d, /no han acabado/); assert.doesNotMatch(d, /Que el PC lo arregle/);
  G.states[`${REPO}#7`] = ["clean"]; await press("Volver a intentarlo");
  await until(() => status("T-001") === "hecho", "en Hecho");
});
test("sin permiso para leer Actions también bloquea", async () => {
  G.states[`${REPO}#7`] = ["unstable"]; G.runs = null;
  await move("T-001");
  assert.deepEqual(G.merged, []); assert.match(await dialog(), /en rojo o sin acabar/);
});
test("si GitHub aún lo calcula, espera y decide con el resultado", async () => {
  G.states[`${REPO}#7`] = ["unknown", "unstable"];
  await move("T-001");
  assert.deepEqual(G.merged, []); assert.equal(status("T-001"), "revision");
});
test("con varios pull requests, uno en rojo los para todos", async () => {
  G.states["prueba/otro#9"] = ["unstable"];
  await move("T-003");
  assert.deepEqual(G.merged, []); assert.equal(status("T-003"), "revision");
});
