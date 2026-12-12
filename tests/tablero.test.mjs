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
    if (st === "closed") return ok({ state: "closed", merged: false });
    return ok({ state: "open", merged: false, draft: false, mergeable: st === "unknown" ? null : st !== "dirty", mergeable_state: st, head: { ref: "agente/x", sha: "abc", repo: { full_name: m[1] } }, base: { ref: "main" } });
  }
  if (path === `/repos/${REPO}/pulls`) return method === "POST" ? ok({ number: 12 }, 201) : ok([]);
  if (path === `/repos/${REPO}`) return ok({ default_branch: "main" });
  if (path.startsWith(`/repos/${REPO}/compare/`)) return ok({ ahead_by: 1 });
  if (path === `/repos/${REPO}/contents/.rsc.json`) return G.rsc ? ok({ catalogVersion: G.rsc }) : ok({}, 404);
  if (path.endsWith("/@ericrisco/rsc/latest")) return ok({ version: G.npm });
  if (path === "/repos/ericrisco/rsc-harness/releases") return ok([{ tag_name: "v4.2.5", body: "* Arregla algo by @x in https://e.com/1" }]);
  if (path === "/repos/prueba/tablero/contents/estado.json") return G.pc ? ok(G.pc) : ok({}, 404);
  if (path === "/repos/prueba/tablero/contents/uso.json") return G.uso ? ok(G.uso) : ok({}, 404);
  if (path === "/repos/prueba/tablero/commits") return ok([{ sha: "nuevo" }]);
  return ok({}, 404);
}

before(async () => {
  server = createServer((_, res) => { res.setHeader("Content-Type", "text/html; charset=utf-8"); res.end(HTML); });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  browser = await puppeteer.launch({ executablePath: process.env.CHROME_PATH || "/usr/bin/google-chrome", headless: true, args: ["--no-sandbox"] });
});
after(async () => { await browser?.close(); server?.close(); });

beforeEach(async () => {
  G = { board: BOARD, merged: [], states: {} };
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
    if (u.hostname !== "api.github.com" && u.hostname !== "registry.npmjs.org") return q.abort();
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
const field = (id, key) => { const b = G.board.split(/^  - id: /m).find((x) => x.startsWith(id)) || ""; return (new RegExp(`^    ${key}: (.*)$`, "m").exec(b) || [])[1]?.trim(); };
const open = (id) => page.evaluate((r, i) => { const p = state.projects.find((x) => x.repo === r); openTask({ ...p.tasks.find((x) => x.id === i), projectName: p.name }); }, REPO, id);
const load = async (board) => { G.board = board; await page.evaluate(() => refresh()); await page.waitForFunction(() => !state.loading); };
const until = async (fn, what) => { for (let i = 0; i < 100; i++) { if (await fn()) return; await new Promise((r) => setTimeout(r, 50)); } assert.fail(`No ha pasado: ${what}`); };

test("enseña las tareas sin errores de JavaScript", async () => {
  const text = await page.evaluate(() => document.body.innerText);
  assert.match(text, /Con pull request/); assert.match(text, /Sin empezar/);
  assert.deepEqual(errors, []);
});
test("dice si el mini PC está encendido y al día", async () => {
  const say = async (version, mins) => {
    G.pc = { updated: new Date(Date.now() - mins * 60000).toISOString(), version, tareas: [] };
    await page.evaluate(async () => { config.repos = ["prueba/demo", "prueba/tablero"]; await loadUsage(); renderUsage(); });
    return page.evaluate(() => document.querySelector(".pcst").textContent);
  };
  assert.equal(await say("nuevo", 1), "Mini PC encendido · al día");
  assert.equal(await say("viejo", 1), "Mini PC encendido · actualización en camino");
  assert.equal(await say("viejo", 90), "Mini PC apagado · se actualizará al encenderse");
  assert.equal(await say(undefined, 90), "Mini PC apagado");
  assert.deepEqual(errors, []);
});
test("enseña el uso de Claude y el de Codex por separado", async () => {
  const w = (u, t) => ({ utilization: u, resetsAt: Math.floor(Date.now() / 1000) + t });
  const read = async () => {
    await page.evaluate(async () => { config.repos = ["prueba/demo", "prueba/tablero"]; await loadUsage(); renderUsage(); });
    return page.evaluate(() => document.getElementById("usage").innerText.replace(/\s+/g, " "));
  };
  G.uso = { updated: new Date().toISOString(), five_hour: w(0.25, 3600), seven_day: w(0.5, 86400) };
  let t = await read();
  assert.match(t, /Claude/); assert.match(t, /25 %/); assert.doesNotMatch(t, /Codex/);
  G.uso.codex = { updated: new Date().toISOString(), five_hour: w(0.1, 3600), seven_day: w(0.8, 86400) };
  t = await read();
  assert.match(t, /Claude.*25 %.*50 %.*Codex.*10 %.*80 %/);
  assert.equal(await page.evaluate(() => modelLabel("codex/gpt-5.6-sol")), "Codex · gpt-5.6-sol");
  G.uso = null;
  assert.deepEqual(errors, []);
});
test("enseña el uso de OpenAI junto al de Claude y lo oculta si no hay", async () => {
  const w = (u, t) => ({ utilization: u, resetsAt: Math.floor(Date.now() / 1000) + t });
  const read = async () => {
    await page.evaluate(async () => { config.repos = ["prueba/demo", "prueba/tablero"]; await loadUsage(); renderUsage(); });
    return page.evaluate(() => document.getElementById("usage").innerText.replace(/\s+/g, " "));
  };
  G.uso = { updated: new Date().toISOString(), five_hour: w(0.25, 3600), seven_day: w(0.5, 86400) };
  const t0 = await read(); assert.doesNotMatch(t0, /OpenAI|null/);
  G.uso.openai = { updated: new Date().toISOString(), plan: "plus", five_hour: w(0.53, 3600), seven_day: w(0.05, 86400) };
  assert.match(await read(), /Claude.*25 %.*50 %.*OpenAI.*53 %.*5 %/);
  G.uso = null;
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
test("crear una tarea prepara el plan, salvo que se desmarque", async () => {
  for (const plan of [true, false]) {
    await page.click("#btn-new");
    await page.select("#new-repo", REPO);
    await page.type("#new-title", plan ? "Con plan" : "Sin plan");
    if (!plan) await page.click("#new-plan");
    await page.click("#new-save");
    await until(() => G.board.includes(plan ? "Con plan" : "Sin plan"), "tarea guardada");
  }
  assert.equal(field("T-004", "status"), "pendiente"); assert.equal(field("T-004", "agent"), "cola");
  assert.equal(field("T-005", "agent"), undefined);
});
test("pasar a En curso la lanza en el PC siguiendo la conversación del plan", async () => {
  await load(BOARD.replace('title: "Sin empezar"', 'title: "Sin empezar"\n    agent: plan\n    agent_session: s-1'));
  await move("T-002", "en_curso");
  assert.equal(status("T-002"), "en_curso"); assert.equal(field("T-002", "agent"), "cola"); assert.equal(field("T-002", "agent_session"), "s-1");
});
test("contestar al plan la deja en pendiente; «Adelante» la pasa a en curso", async () => {
  await load(BOARD.replace('title: "Sin empezar"', 'title: "Sin empezar"\n    agent: plan\n    agent_session: s-1'));
  await open("T-002");
  await page.type("#reply", "Mejor en azul"); await press("Contestar y rehacer el plan");
  await until(() => field("T-002", "agent") === "cola", "en cola");
  assert.equal(status("T-002"), "pendiente"); assert.match(field("T-002", "agent_request"), /Mejor en azul/);
  await load(BOARD.replace('title: "Sin empezar"', 'title: "Sin empezar"\n    agent: plan\n    agent_session: s-1'));
  await open("T-002"); await press("Adelante, hazlo");
  await until(() => status("T-002") === "en_curso", "en curso"); assert.equal(field("T-002", "agent"), "cola");
  assert.deepEqual(errors, []);
});
const PLANNED = BOARD.replace('title: "Sin empezar"', 'title: "Sin empezar"\n    agent: plan\n    agent_session: s-1\n    agent_subtasks: "true"')
  .replace("  - id: T-003", '    subtasks:\n      - title: "Uno"\n        status: pendiente\n        notes: "crear uno"\n      - title: "Dos"\n        status: pendiente\n  - id: T-003');
const titles = () => [...G.board.matchAll(/^      - title: (.*)$/gm)].map((m) => m[1].replace(/"/g, ""));

test("las subtareas del plan se pueden cambiar antes de «Adelante»", async () => {
  await load(PLANNED); await open("T-002");
  assert.equal(await page.evaluate(() => document.getElementById("steps").value), "Uno | crear uno\nDos");
  await page.evaluate(() => { document.getElementById("steps").value = "Uno | crear uno y probarlo\n- Tres"; });
  await press("Adelante, hazlo");
  await until(() => status("T-002") === "en_curso", "en curso");
  assert.deepEqual(titles(), ["Uno", "Tres"]); assert.match(G.board, /notes: "crear uno y probarlo"/); assert.equal(field("T-002", "agent"), "cola");
  assert.deepEqual(errors, []);
});

test("sin tocarlas se quedan igual, y borrarlas todas la hace de una vez", async () => {
  await load(PLANNED); await open("T-002"); await press("Adelante, hazlo");
  await until(() => status("T-002") === "en_curso", "en curso"); assert.deepEqual(titles(), ["Uno", "Dos"]);
  await load(PLANNED); await open("T-002");
  await page.evaluate(() => { document.getElementById("steps").value = ""; });
  await press("Adelante, hazlo");
  await until(() => status("T-002") === "en_curso", "en curso");
  assert.deepEqual(titles(), []); assert.equal(field("T-002", "agent_subtasks"), undefined);
});

test("«Empezar de cero» deja las subtareas sin hacer", async () => {
  await load(PLANNED.replace("agent: plan", "agent: error").replace('status: pendiente\n        notes', 'status: hecho\n        result: "ya"\n        notes'));
  await open("T-002"); await press("Empezar de cero");
  await until(() => field("T-002", "agent") === "cola", "en cola");
  assert.doesNotMatch(G.board, /status: hecho|result:/);
});

test("si se corta a mitad de una subtarea se puede reintentar aunque no haya conversación", async () => {
  await load(PLANNED.replace("agent: plan\n    agent_session: s-1", "agent: error").replace('agent_subtasks: "true"\n    status: pendiente', 'agent_subtasks: "true"\n    status: revision'));
  await open("T-002"); await press("Reintentar donde se quedó");
  await until(() => field("T-002", "agent") === "cola", "en cola"); assert.equal(status("T-002"), "en_curso");
});

test("devolver a En curso algo en revisión pide qué cambiar", async () => {
  await move("T-001", "en_curso");
  assert.equal(status("T-001"), "revision");
  await page.type("#reply", "Más grande"); await press("Enviar");
  await until(() => status("T-001") === "en_curso", "en curso");
  assert.equal(field("T-001", "agent"), "cola"); assert.match(field("T-001", "agent_request"), /Más grande/);
});
test("el visto bueno fusiona y pasa a Hecho", async () => {
  await open("T-001"); await press("Visto bueno");
  await until(() => status("T-001") === "hecho", "en Hecho"); assert.deepEqual(G.merged, [`${REPO}#7`]);
});
test("con varios pull requests los fusiona todos", async () => {
  await move("T-003");
  assert.deepEqual(G.merged, [`${REPO}#7`, "prueba/otro#9"]); assert.equal(status("T-003"), "hecho");
});
test("con conflictos la manda al PC para que los resuelva y la cierre", async () => {
  G.states[`${REPO}#7`] = ["dirty"];
  await move("T-001");
  assert.deepEqual(G.merged, []);
  await until(() => status("T-001") === "en_curso", "en curso"); assert.equal(field("T-001", "agent"), "cola"); assert.equal(field("T-001", "agent_merge"), "true");
});
test("con la página desfasada, Hecho también fusiona", async () => {
  const pr = `\n    pr: https://github.com/${REPO}/pull/7\n`;
  await load(BOARD.replace(pr, "\n"));   // lo que ve la página: sin pull request
  G.board = BOARD;                        // lo que hay ya en GitHub
  await move("T-001");
  assert.deepEqual(G.merged, [`${REPO}#7`]); assert.equal(status("T-001"), "hecho");
});
test("un pull request cerrado no deja la tarea en Hecho sin preguntar", async () => {
  G.states[`${REPO}#7`] = ["closed"];
  await move("T-001");
  assert.equal(status("T-001"), "revision"); assert.match(await dialog(), /cerrado sin fusionar/);
  await press("Descartar el cambio y cerrar la tarea");
  await until(() => status("T-001") === "hecho", "en Hecho");
});
test("una rama sin pull request se fusiona igual", async () => {
  await load(BOARD.replace('title: "Sin empezar"\n    status: pendiente', 'title: "Sin empezar"\n    status: revision\n    agent_branch: agente/y'));
  await move("T-002");
  assert.deepEqual(G.merged, [`${REPO}#12`]); assert.equal(status("T-002"), "hecho");
});
test("avisa de un harness nuevo: instalarlo crea una tarea y descartarlo lo calla", async () => {
  G.rsc = "4.2.4"; G.npm = "4.2.5";
  const load2 = async () => { await page.evaluate(async () => { state.harnessAt = 0; await loadHarness(); renderBanner(); }); return page.evaluate(() => document.getElementById("banner").innerText); };
  assert.match(await load2(), /harness 4\.2\.4 → 4\.2\.5/);
  const click = (l) => page.evaluate((x) => [...document.querySelectorAll("#banner button")].find((b) => b.textContent === x).click(), l);
  await click("Instalar");
  await until(() => /Actualizar el harness a 4.2.5/.test(G.board), "tarea creada");
  assert.equal(status("T-004"), "en_curso"); assert.equal(field("T-004", "agent"), "cola");
  await until(async () => /Ver T-004/.test(await page.evaluate(() => document.getElementById("banner").innerText)), "enlace a la tarea");
  await load(BOARD); await load2(); await click("Descartar");
  await until(() => /harness_descartada: "4.2.5"/.test(G.board), "descartada");
  assert.doesNotMatch(await load2(), /harness/);
  G.npm = "4.2.6"; assert.match(await load2(), /4\.2\.6/);
  assert.deepEqual(errors, []);
});
test("la casilla de revisión se guarda en la tarea y se puede quitar", async () => {
  const click = () => page.evaluate(() => document.getElementById("task-review").click());
  await open("T-002"); await click();
  await until(() => field("T-002", "review") === true || field("T-002", "review") === "true", "marcada");
  await load(G.board); await open("T-002");
  assert.equal(await page.evaluate(() => document.getElementById("task-review").checked), true);
  await click();
  await until(() => !field("T-002", "review"), "quitada");
});
test("si el plan falla se puede reintentar sin salir de pendiente", async () => {
  await load(BOARD.replace('title: "Sin empezar"', 'title: "Sin empezar"\n    agent: error\n    agent_session: s-1'));
  await open("T-002"); await press("Reintentar donde se quedó");
  await until(() => field("T-002", "agent") === "cola", "en cola"); assert.equal(status("T-002"), "pendiente");
});
