/**
 * Harness Node del plugin `tgc-tunnel-dsh` (sin DSH real).
 *
 * Mockea Cordis (`ctx`), el agente y `child_process.spawn` para verificar:
 *  - registro de `/tgc-tunnel` y ciclo de vida;
 *  - NDJSON del bridge (hello/ready/prompt/detach);
 *  - comandos del harness v1.4 (/models, /sessions, /compact, /commands, /h).
 *
 * Uso: node tests/js/tgc-tunnel-harness.mjs   (lo lanza tests/test_dsh_plugin.py)
 */
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { EventEmitter } from "node:events";
import { PassThrough } from "node:stream";
import { pathToFileURL } from "node:url";

const ROOT = path.resolve(process.cwd());
const PLUGIN_DIR = path.join(ROOT, "telegram_cli", "plugins", "tunnel-dsh");
const TMP = fs.mkdtempSync(path.join(os.tmpdir(), "tgc-dsh-harness-"));
// Logs y estado del plugin van a un TGC_HOME temporal, nunca al real.
process.env.TGC_HOME = path.join(TMP, "tgc-home");
// En el arranque del harness no debe dispararse el auto-open del apply();
// los tests de recarga bajan este valor a mano.
process.env.TGC_TUNNEL_AUTO_DELAY_MS = "3600000";

const results = [];
let failures = 0;
function check(name, condition, detail = "") {
  const ok = Boolean(condition);
  if (!ok) failures += 1;
  results.push(`${ok ? "OK  " : "FAIL"} ${name}${detail ? ` :: ${detail}` : ""}`);
}
const tick = (ms = 30) => new Promise((resolve) => setTimeout(resolve, ms));

// ---------------------------------------------------------------------------
// Renderiza el plugin sustituyendo __TGC_BIN__ por un argv de prueba.
// ---------------------------------------------------------------------------
const source = fs.readFileSync(path.join(PLUGIN_DIR, "index.js"), "utf8");
if (!source.includes("__TGC_BIN__")) throw new Error("falta el placeholder __TGC_BIN__");
const rendered = source.replaceAll(
  "__TGC_BIN__",
  JSON.stringify([process.execPath, "fake-bridge.mjs"]),
);
const modulePath = path.join(TMP, "index.rendered.mjs");
fs.writeFileSync(modulePath, rendered, "utf8");
const plugin = await import(`${pathToFileURL(modulePath).href}?v=${Date.now()}`);

// ---------------------------------------------------------------------------
// Mock de spawn: hijo en memoria con stdio "pipe".
// ---------------------------------------------------------------------------
let lastChild = null;
let lastAskChild = null;
let lastSpawnArgs = [];
let spawnCount = 0;
function makeFakeChild() {
  const child = new EventEmitter();
  child.stdin = new PassThrough();
  child.stdout = new PassThrough();
  child.stderr = new PassThrough();
  child.writes = [];
  child.stdin.on("data", (buffer) => {
    for (const line of String(buffer).split("\n")) {
      if (line.trim()) child.writes.push(line.trim());
    }
  });
  child.stdinEnded = false;
  const originalEnd = child.stdin.end.bind(child.stdin);
  child.stdin.end = (...args) => {
    child.stdinEnded = true;
    return originalEnd(...args);
  };
  child.killed = false;
  child.pid = 4242;
  child.kill = () => {
    if (child.killed) return;
    child.killed = true;
    child.emit("exit", 0, null);
  };
  return child;
}
const fakeSpawn = (command, args = [], options = {}) => {
  spawnCount += 1;
  lastSpawnArgs = Array.isArray(args) ? args.map(String) : [];
  const child = makeFakeChild();
  // `tgc ask` se lanza como subproceso aparte del bridge: mismo fake, distinto rol.
  if (lastSpawnArgs.includes("ask")) {
    lastAskChild = child;
  } else {
    lastChild = child;
  }
  return child;
};
function parseWrites() {
  return lastChild.writes
    .map((line) => {
      try {
        return JSON.parse(line);
      } catch {
        return null;
      }
    })
    .filter(Boolean);
}
async function sendFromBridge(payload) {
  lastChild.stdout.write(`${JSON.stringify(payload)}\n`);
  await tick(40);
}

// ---------------------------------------------------------------------------
// Mock de Cordis + servicios del harness.
// ---------------------------------------------------------------------------
const listeners = new Map();
const registered = [];
const effects = [];
const selected = [];
const executed = [];
const followups = [];
const agent = {
  id: "session-aaaa1111",
  status: "idle",
  session: { id: "session-aaaa1111", header: { cwd: "C:\\proj\\telegram-cli" } },
  model: {
    current: () => ({ provider: "opencode-go", model: "deepseek-v4.1-flash" }),
    select: (selection) => selected.push(selection),
  },
  followup: async (message) => {
    followups.push(message);
  },
  cancel: async () => {},
};
const otherRunning = {
  id: "session-bbbb2222",
  status: "running",
  session: { id: "session-bbbb2222", header: { cwd: "C:\\proj\\otro" } },
};
const otherIdle = {
  id: "session-cccc3333",
  status: "idle",
  session: { id: "session-cccc3333", header: { cwd: "C:\\proj\\tercero" } },
};
const services = {
  commands: {
    register(definition) {
      registered.push(definition);
      return () => {
        definition.__disposed = true;
      };
    },
    list: () => [
      { name: "goal", description: "Gestiona el objetivo de la sesión" },
      { name: "compact", description: "Compacta el historial" },
    ],
    execute: async (target, line) => {
      executed.push({ agent: target, line });
      if (line === "/compact") {
        return {
          commandId: "cmd-0",
          result: { kind: "success", text: "Compacted 3 history items (~4242 tokens)." },
        };
      }
      if (line.startsWith("/goal")) {
        return { commandId: "cmd-1", result: { kind: "success", text: "objetivo: cerrar v1.4" } };
      }
      if (line.startsWith("/fail")) {
        return { commandId: "cmd-2", result: { kind: "error", text: "eso falló" } };
      }
      return undefined;
    },
  },
  agents: {
    list: () => [agent, otherRunning, otherIdle],
    serializeImageAdmission: async (target, operation) => operation(),
  },
  llm: {
    listProviders: () => [
      { id: "opencode-go", name: "OpenCode Go" },
      { id: "deepseek-official", name: "DeepSeek" },
    ],
    listModels: async (provider) =>
      provider === "opencode-go"
        ? [{ provider, id: "deepseek-v4.1-flash" }, { provider, id: "deepseek-v4.1-pro" }]
        : [{ provider, id: "deepseek-flash" }],
    resolveCallConfig: async (selection) => {
      const known =
        selection.provider === "opencode-go" ||
        (selection.provider === "deepseek-official" &&
          selection.model === "deepseek-flash");
      if (selection.provider === "deepseek-official") {
        throw new Error("falta DEEPSEEK_API_KEY");
      }
      if (!known) throw new Error(`modelo no disponible: ${selection.provider}/${selection.model}`);
      return { config: selection };
    },
  },
  compaction: {
    compactNow: async () => ({ shadowedSeqs: [1, 2, 3], shadowedTokenCount: 4242 }),
  },
  sessionTitle: {
    get: (session) =>
      session?.id === "session-bbbb2222"
        ? { title: "Sesión de trabajo" }
        : undefined,
  },
  attachments: {
    saveImages: async (inputs) =>
      inputs.map((input, index) => ({
        attachmentId: `sha256:${String(index).padStart(64, "0")}`,
        mediaType: input.mediaType,
        width: 1,
        height: 1,
        bytes: input.data.byteLength,
        ...(input.name ? { name: input.name } : {}),
      })),
    saveFile: async (input) => ({
      attachmentId: `sha256:${"f".repeat(64)}`,
      name: input.name ?? "file",
      bytes: input.data.byteLength,
    }),
    readImage: async (ref) => ({ ref, data: new Uint8Array([0x89, 0x50, 0x4e, 0x47]) }),
    readFileStream: async function* () {
      yield new Uint8Array([1, 2, 3]);
    },
    imageHostPath: () => imageHostFile,
    fileHostPath: () => fileHostFile,
  },
};
const ctx = {
  get(name) {
    return services[name];
  },
  commands: services.commands,
  agents: services.agents,
  llm: services.llm,
  on(eventName, listener) {
    const list = listeners.get(eventName) ?? [];
    list.push(listener);
    listeners.set(eventName, list);
    return () => {
      const index = list.indexOf(listener);
      if (index >= 0) list.splice(index, 1);
    };
  },
  effect(callback) {
    const dispose = callback();
    if (typeof dispose === "function") effects.push(dispose);
    return dispose;
  },
};

// ---------------------------------------------------------------------------
// apply() / openTunnel()
// ---------------------------------------------------------------------------
plugin.apply(ctx);
plugin.__internals.setSpawn(fakeSpawn);
check("apply() registra /tgc-tunnel", registered.length === 1 && registered[0].name === "tgc-tunnel");
check("apply() engancha ctx.effect", effects.length === 1);

const handle = plugin.__internals.openTunnel({ agent, ctx, spawnImpl: fakeSpawn });
await tick();
const hello = parseWrites()[0];
check(
  "hello anuncia el comando del harness en capabilities",
  hello?.type === "hello" && hello?.capabilities?.commands === true,
  JSON.stringify(hello),
);

// ---------------------------------------------------------------------------
// Comandos del harness vía NDJSON (como los manda `tgc tunnel bridge`)
// ---------------------------------------------------------------------------
async function runCommand(line, id = "c1") {
  const before = parseWrites().length;
  await sendFromBridge({ type: "command", id, line });
  return parseWrites().slice(before).find((event) => event.type === "command_result");
}

let result = await runCommand("/models");
check(
  "/models lista modelos y marca el actual",
  result?.ok === true &&
    result.text.includes("opencode-go/deepseek-v4.1-flash ← actual") &&
    result.text.includes("deepseek-official/deepseek-flash"),
  JSON.stringify(result),
);
check("/models conserva el id del comando", result?.id === "c1", JSON.stringify(result));

result = await runCommand("/models 2", "c2");
check(
  "/models N selecciona por índice",
  result?.ok === true &&
    selected.length === 1 &&
    selected[0].provider === "opencode-go" &&
    selected[0].model === "deepseek-v4.1-pro",
  JSON.stringify({ result, selected }),
);

result = await runCommand("/models 999", "c3");
check("/models N fuera de rango avisa", result?.ok === false && /No encontré/.test(result.text));

result = await runCommand("/models 3", "c3b");
check(
  "/models valida el modelo antes de seleccionarlo",
  result?.ok === false && /no está disponible/.test(result.text) && selected.length === 1,
  JSON.stringify(result),
);

result = await runCommand("/sessions", "c4");
check(
  "/sessions lista las sesiones vivas y marca la del túnel",
  result?.ok === true &&
    result.text.includes("aaaa1111") &&
    result.text.includes("← este túnel") &&
    result.text.includes("bbbb2222") &&
    result.text.includes("⏳"),
  JSON.stringify(result.text),
);

result = await runCommand("/compact", "c5");
check(
  "/compact usa el comando /compact del preset y resume",
  result?.ok === true && result.text.includes("history items") && result.text.includes("4242"),
  JSON.stringify(result),
);

result = await runCommand("/commands", "c6");
check(
  "/commands lista los comandos registrados",
  result?.ok === true && result.text.includes("/goal") && result.text.includes("/compact"),
  JSON.stringify(result),
);

result = await runCommand("/h /goal cerrar v1.4", "c7");
check(
  "/h ejecuta el comando del harness y devuelve su texto",
  result?.ok === true &&
    result.text === "objetivo: cerrar v1.4" &&
    executed.at(-1)?.line === "/goal cerrar v1.4",
  JSON.stringify({ result, executed: executed.at(-1) }),
);

result = await runCommand("/h /fail", "c8");
check("/h propaga el error del comando", result?.ok === false && result.text === "eso falló");

result = await runCommand("/h /nope", "c9");
check(
  "/h con comando desconocido explica",
  result?.ok === false && /no conoce el comando/.test(result.text),
  JSON.stringify(result),
);

result = await runCommand("/desconocido", "c10");
check(
  "comando harness desconocido → ayuda",
  result?.ok === false && result.text.includes("/models"),
  JSON.stringify(result),
);

result = await runCommand("/h", "c11");
check("/h sin argumentos muestra la ayuda", result?.ok === true && result.text.includes("/sessions"));

// ---------------------------------------------------------------------------
// /compact sin comando ni servicio (perfil sin compaction)
// ---------------------------------------------------------------------------
const savedExecute = services.commands.execute;
const savedCompaction = services.compaction;
services.commands.execute = async () => undefined;
delete services.compaction;
result = await runCommand("/compact", "c12");
check(
  "/compact sin comando ni servicio avisa claro",
  result?.ok === false && /no está habilitada/.test(result.text),
  JSON.stringify(result),
);
services.commands.execute = savedExecute;
services.compaction = savedCompaction;

let imageHostFile = "";
let fileHostFile = "";

// ---------------------------------------------------------------------------
// Adjuntos (v1.5)
// ---------------------------------------------------------------------------
const inboundImage = path.join(TMP, "foto.png");
fs.writeFileSync(
  inboundImage,
  Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 1, 2, 3, 4]),
);
const inboundDoc = path.join(TMP, "informe.txt");
fs.writeFileSync(inboundDoc, "hola", "utf8");

followups.length = 0;
await sendFromBridge({
  type: "media",
  id: "m1",
  caption: "mirá esto",
  files: [
    { path: inboundImage, kind: "photo", name: "foto.png", mime: "image/png", size: 12 },
    { path: inboundDoc, kind: "document", name: "informe.txt", mime: "text/plain", size: 4 },
  ],
});
await tick(120);
const inboundMessage = followups.at(-1);
check(
  "media → followup con texto, imagen y archivo",
  inboundMessage?.content?.[0]?.type === "text" &&
    inboundMessage.content[0].text.includes("mirá esto") &&
    inboundMessage.content.some((block) => block.type === "image") &&
    inboundMessage.content.some((block) => block.type === "file"),
  JSON.stringify(inboundMessage),
);
check(
  "media → acuse en Telegram (note)",
  parseWrites().some((event) => event.type === "note" && event.text.includes("Recibí")),
);

const savedAttachments = services.attachments;
delete services.attachments;
followups.length = 0;
await sendFromBridge({
  type: "media",
  id: "m2",
  files: [{ path: inboundDoc, kind: "document", name: "informe.txt", size: 4 }],
});
await tick(120);
check(
  "media sin servicio attachments → fallback de texto con ruta",
  followups.at(-1)?.content?.length === 1 &&
    followups.at(-1).content[0].type === "text" &&
    followups.at(-1).content[0].text.includes(inboundDoc),
  JSON.stringify(followups.at(-1)),
);
services.attachments = savedAttachments;

imageHostFile = path.join(TMP, "out.png");
fs.writeFileSync(imageHostFile, Buffer.from([0x89, 0x50, 0x4e, 0x47, 5, 6, 7, 8]));
fileHostFile = path.join(TMP, "salida.txt");
fs.writeFileSync(fileHostFile, "salida", "utf8");

const emitSessionEvent = (payload) => {
  for (const listener of listeners.get("session/event") ?? []) listener(agent.session, payload);
};

// Los mensajes inyectados por el túnel (source `tgc-tunnel`) no se espejan de
// vuelta a Telegram; los escritos en la app (source `user`) sí.
const beforeEcho = parseWrites().length;
emitSessionEvent({
  type: "user/message",
  data: { content: [{ type: "text", text: "eco del túnel" }], source: { kind: "tgc-tunnel" } },
});
await tick(60);
check(
  "mensaje inyectado por el túnel no se espeja de vuelta",
  !parseWrites().slice(beforeEcho).some(
    (event) => event.type === "user_message" && event.text === "eco del túnel",
  ),
);
emitSessionEvent({
  type: "user/message",
  data: { content: [{ type: "text", text: "escrito en la app" }], source: { kind: "user" } },
});
await tick(60);
check(
  "mensaje escrito en la app sí se espeja",
  parseWrites().some(
    (event) => event.type === "user_message" && event.text === "escrito en la app",
  ),
);

const beforeOut = parseWrites().length;
emitSessionEvent({
  type: "tool/result",
  data: {
    message: {
      source: { callId: "t-img" },
      content: [
        { type: "image", attachment: { attachmentId: `sha256:${"a".repeat(64)}` } },
        {
          type: "file",
          attachment: {
            attachmentId: `sha256:${"b".repeat(64)}`,
            name: "salida.txt",
            bytes: 6,
          },
        },
      ],
    },
  },
});
await tick(150);
let mediaOut = parseWrites().slice(beforeOut).filter((event) => event.type === "media_out");
check(
  "tool/result con imagen/archivo → media_out",
  mediaOut.some((event) => event.kind === "image" && fs.existsSync(event.path)) &&
    mediaOut.some((event) => event.path === fileHostFile),
  JSON.stringify(mediaOut),
);

const beforePresent = parseWrites().length;
emitSessionEvent({
  type: "tool/call",
  data: {
    callId: "p-1",
    name: "present",
    arguments: JSON.stringify({ files: [{ path: inboundDoc }] }),
  },
});
emitSessionEvent({
  type: "tool/result",
  data: { message: { source: { callId: "p-1" }, content: [{ type: "text", text: "ok" }] } },
});
await tick(120);
mediaOut = parseWrites().slice(beforePresent).filter((event) => event.type === "media_out");
check(
  "present → media_out del archivo entregado",
  mediaOut.some((event) => event.path === inboundDoc),
  JSON.stringify(mediaOut),
);

// ---------------------------------------------------------------------------
// Sigue funcionando el resto del bridge: prompt, stream y detach
// ---------------------------------------------------------------------------
await sendFromBridge({ type: "prompt", id: "p1", text: "revisá los tests" });
check(
  "prompt de Telegram sigue funcionando",
  plugin.__internals.tunnels.get(agent.id) === handle,
);

await sendFromBridge({ type: "detach" });
await tick(80);
check(
  "detach cierra el túnel",
  plugin.__internals.tunnels.size === 0 && lastChild.stdinEnded === true,
);

// ---------------------------------------------------------------------------
// Auto-reconnect: estado persistente, respawn y auto-open al recargar
// ---------------------------------------------------------------------------
const AUTO_HOME = path.join(TMP, "auto-home");
fs.mkdirSync(AUTO_HOME, { recursive: true });
process.env.TGC_HOME = AUTO_HOME;
delete process.env.TGC_TUNNEL_AUTO;
plugin.__internals.setAutoBackoffForTests([5, 5, 5]);
const autoStatePath = plugin.__internals.autoStatePath();
const autoStateFixture = (overrides = {}) =>
  plugin.__internals.writeAutoState({
    session: agent.id,
    cwd: agent.session.header.cwd,
    title: "Sesión de prueba",
    ...overrides,
  });
const autoLogText = () => {
  try {
    return fs.readFileSync(path.join(AUTO_HOME, "logs", "tunnel-dsh.log"), "utf8");
  } catch {
    return "";
  }
};
const closeTunnels = () => {
  plugin.__internals.closeAll("harness-reset");
  for (const handle of [...plugin.__internals.tunnels.values()]) handle.close("harness-reset");
  plugin.__internals.tunnels.clear();
};

// 1) Primer uso (sin estado) → nunca auto-abre.
plugin.__internals.clearAutoState("harness");
let spawnsBefore = spawnCount;
let opened = await plugin.__internals.attemptAutoOpen({ ctx, delayMs: 5, spawnImpl: fakeSpawn });
check(
  "auto-open sin estado no abre",
  opened.opened === false && opened.reason === "no-state" && spawnCount === spawnsBefore,
  JSON.stringify(opened),
);

// 2) Con estado enabled y fresco → auto-open (resuelve la sesión con `agents`).
autoStateFixture();
spawnsBefore = spawnCount;
opened = await plugin.__internals.attemptAutoOpen({ ctx, delayMs: 5, spawnImpl: fakeSpawn });
const autoHandle = opened.handle;
check(
  "auto-open con estado abre y resuelve la sesión con agents",
  opened.opened === true && autoHandle?.sessionId === agent.id && spawnCount === spawnsBefore + 1,
  JSON.stringify({ opened: opened.opened, reason: opened.reason }),
);
check(
  "auto-open escribe hello del bridge reabierto",
  parseWrites().some((event) => event.type === "hello" && event.session === agent.id),
);
const autoStateOnDisk = JSON.parse(fs.readFileSync(autoStatePath, "utf8"));
check(
  "estado persistido con enabled/session/updated_at",
  autoStateOnDisk.enabled === true &&
    autoStateOnDisk.session === agent.id &&
    Number.isFinite(Date.parse(autoStateOnDisk.updated_at)),
  JSON.stringify(autoStateOnDisk),
);
const autoStateMode = fs.statSync(autoStatePath).mode & 0o777;
if (process.platform === "win32") {
  // Windows no expone el modo POSIX: el plugin hace chmod best-effort (0600 en
  // NTFS se traduce a "solo lectura" del propietario, no hay bits rwx reales).
  check("estado persistido 0600 (Windows: modo POSIX no aplica)", autoStateMode === 0o666, autoStateMode.toString(8));
} else {
  check("estado persistido con permisos 0600", autoStateMode === 0o600, autoStateMode.toString(8));
}
closeTunnels();
await tick(30);

// 3) Estado caducado (>12h) → no abre y se limpia.
fs.writeFileSync(
  autoStatePath,
  JSON.stringify({
    enabled: true,
    agent: "dsh",
    session: agent.id,
    cwd: agent.session.header.cwd,
    title: "Vieja",
    updated_at: new Date(Date.now() - 13 * 60 * 60 * 1000).toISOString(),
  }),
);
spawnsBefore = spawnCount;
const stale = await plugin.__internals.attemptAutoOpen({ ctx, delayMs: 5, spawnImpl: fakeSpawn });
check(
  "auto-open con estado >12h no abre",
  stale.opened === false && stale.reason === "stale" && !fs.existsSync(autoStatePath),
  JSON.stringify(stale),
);

// 4) TGC_TUNNEL_AUTO=0 desactiva todo.
autoStateFixture();
process.env.TGC_TUNNEL_AUTO = "0";
spawnsBefore = spawnCount;
const disabled = await plugin.__internals.attemptAutoOpen({ ctx, delayMs: 5, spawnImpl: fakeSpawn });
check(
  "TGC_TUNNEL_AUTO=0 desactiva auto-open",
  disabled.opened === false && disabled.reason === "disabled" && spawnCount === spawnsBefore,
  JSON.stringify(disabled),
);
delete process.env.TGC_TUNNEL_AUTO;
plugin.__internals.clearAutoState("harness");

// 4b) El interruptor global también impide el respawn.
autoStateFixture();
plugin.__internals.openTunnel({ agent, ctx, spawnImpl: fakeSpawn });
await tick(20);
const envOffChild = lastChild;
spawnsBefore = spawnCount;
process.env.TGC_TUNNEL_AUTO = "0";
envOffChild.emit("exit", 1, null);
await tick(30);
check("TGC_TUNNEL_AUTO=0 tampoco respawnea", spawnCount === spawnsBefore);
delete process.env.TGC_TUNNEL_AUTO;
closeTunnels();
plugin.__internals.clearAutoState("harness");
await tick(20);

// 5) Caída inesperada → hasta 3 respawns con backoff, luego se detiene.
autoStateFixture();
plugin.__internals.openTunnel({ agent, ctx, spawnImpl: fakeSpawn });
await tick(20);
const baseSpawns = spawnCount;
for (let attempt = 0; attempt < 4; attempt += 1) {
  lastChild.emit("exit", 1, null);
  await tick(30); // cubre el backoff inyectado (5 ms)
}
const respawns = spawnCount - baseSpawns;
check("respawn limitado a 3 (sin bucles infinitos)", respawns === 3, `respawns=${respawns}`);
check("tras agotar reintentos no queda túnel registrado", plugin.__internals.tunnels.size === 0);
check(
  "el respawn deja rastro en tunnel-dsh.log",
  /auto-reconnect: reintento 1\/3/.test(autoLogText()) &&
    /agotados 3 reintentos/.test(autoLogText()),
);
plugin.__internals.clearAutoState("harness");
await tick(20);

// 5b) El bridge puede avisar su cierre (daemon caído/timeout) antes de morir:
//     también cuenta como caída inesperada y se reintenta.
autoStateFixture();
spawnsBefore = spawnCount;
plugin.__internals.openTunnel({ agent, ctx, spawnImpl: fakeSpawn });
await tick(20);
await sendFromBridge({ type: "closed", reason: "daemon no disponible" });
await tick(40);
check(
  "cierre inesperado avisado por el bridge → respawn",
  spawnCount === spawnsBefore + 2,
  `spawns=${spawnCount - spawnsBefore}`,
);
closeTunnels();
plugin.__internals.clearAutoState("harness");
await tick(20);

// 6) /tgc-tunnel off cierra, borra el estado y no reabre.
autoStateFixture();
plugin.__internals.openTunnel({ agent, ctx, spawnImpl: fakeSpawn });
await tick(20);
const offChild = lastChild;
const spawnsBeforeOff = spawnCount;
const offAnswer = await registered[0].handler({ agent, rawInput: "off" });
check(
  "/tgc-tunnel off cierra y borra el estado",
  offAnswer?.kind === "success" &&
    plugin.__internals.tunnels.size === 0 &&
    !fs.existsSync(autoStatePath),
  JSON.stringify({ answer: offAnswer?.kind, tunnels: plugin.__internals.tunnels.size }),
);
offChild.emit("exit", 0, null);
await tick(30);
check("off no reabre el túnel", spawnCount === spawnsBeforeOff);

// 7) Hook de carga/recarga de Cordis: una instancia NUEVA con estado fresco
//    reabre sola tras el delay; sin estado (primer uso) no abre nada.
const loadHome = path.join(TMP, "load-home");
fs.mkdirSync(path.join(loadHome, "logs"), { recursive: true });
process.env.TGC_HOME = loadHome;
process.env.TGC_TUNNEL_AUTO_DELAY_MS = "10";
fs.writeFileSync(
  path.join(loadHome, "tunnel-dsh-auto.json"),
  JSON.stringify({
    enabled: true,
    agent: "dsh",
    session: agent.id,
    cwd: agent.session.header.cwd,
    title: "Sesión previa",
    updated_at: new Date().toISOString(),
  }),
);
const makeCtx = () => {
  const cleanups = [];
  return {
    cleanups,
    ctx: {
      get: (name) => services[name],
      commands: { register: () => () => {} },
      agents: services.agents,
      on: () => () => {},
      effect: (callback) => {
        const dispose = callback();
        cleanups.push(dispose);
        return dispose;
      },
    },
  };
};
const loaded = makeCtx();
const pluginLoaded = await import(`${pathToFileURL(modulePath).href}?v=auto-load`);
pluginLoaded.__internals.setSpawn(fakeSpawn);
pluginLoaded.apply(loaded.ctx);
await tick(90);
check(
  "recargar el plugin con estado <12h reabre el túnel solo",
  pluginLoaded.__internals.tunnels.get(agent.id) !== undefined,
  `tunnels=${pluginLoaded.__internals.tunnels.size}`,
);
const loadedHadTunnel = pluginLoaded.__internals.tunnels.get(agent.id) !== undefined;
for (const dispose of loaded.cleanups) dispose();
check(
  "al descargar el plugin (harness cerrándose) se cierra el túnel abierto",
  loadedHadTunnel && pluginLoaded.__internals.tunnels.size === 0,
  `tunnels=${pluginLoaded.__internals.tunnels.size}`,
);
pluginLoaded.__internals.clearAutoState("harness");
await tick(20);

const freshHome = path.join(TMP, "fresh-home");
fs.mkdirSync(freshHome, { recursive: true });
process.env.TGC_HOME = freshHome;
const freshCtx = makeCtx();
const pluginFresh = await import(`${pathToFileURL(modulePath).href}?v=auto-fresh`);
pluginFresh.__internals.setSpawn(fakeSpawn);
spawnsBefore = spawnCount;
pluginFresh.apply(freshCtx.ctx);
await tick(80);
check(
  "primer uso sin estado no auto-abre al cargar",
  pluginFresh.__internals.tunnels.size === 0 && spawnCount === spawnsBefore,
  `tunnels=${pluginFresh.__internals.tunnels.size}`,
);
for (const dispose of freshCtx.cleanups) dispose();

// 8) Estado guardado de OTRA sesión: no se reabre (solo la misma sesión).
const mismatchHome = path.join(TMP, "mismatch-home");
fs.mkdirSync(mismatchHome, { recursive: true });
process.env.TGC_HOME = mismatchHome;
fs.writeFileSync(
  path.join(mismatchHome, "tunnel-dsh-auto.json"),
  JSON.stringify({
    enabled: true,
    agent: "dsh",
    session: "session-otra-distinta",
    cwd: agent.session.header.cwd,
    title: "Otra sesión",
    updated_at: new Date().toISOString(),
  }),
);
const mismatchCtx = makeCtx();
const pluginMismatch = await import(`${pathToFileURL(modulePath).href}?v=auto-mismatch`);
pluginMismatch.__internals.setSpawn(fakeSpawn);
spawnsBefore = spawnCount;
pluginMismatch.apply(mismatchCtx.ctx);
await tick(80);
check(
  "estado de otra sesión no se reabre (solo la misma)",
  pluginMismatch.__internals.tunnels.size === 0 && spawnCount === spawnsBefore,
  `tunnels=${pluginMismatch.__internals.tunnels.size}`,
);
for (const dispose of mismatchCtx.cleanups) dispose();
pluginMismatch.__internals.clearAutoState("harness");

// 9) Watchdog de sesión: si la sesión del túnel desaparece (harness/sesión
//    cerrada), el plugin cierra el túnel y olvida el auto-reopen.
process.env.TGC_TUNNEL_SESSION_WATCH_MS = "20";
autoStateFixture();
plugin.__internals.openTunnel({ agent, ctx, spawnImpl: fakeSpawn });
await tick(30);
const watchList = services.agents.list;
services.agents.list = () => [otherRunning, otherIdle];
await tick(140);
check(
  "si la sesión desaparece, cierra el túnel y olvida el auto-reopen",
  plugin.__internals.tunnels.size === 0 && !fs.existsSync(autoStatePath),
  `tunnels=${plugin.__internals.tunnels.size}`,
);
services.agents.list = watchList;
delete process.env.TGC_TUNNEL_SESSION_WATCH_MS;
closeTunnels();
plugin.__internals.clearAutoState("harness");

// 10) Preguntas del agente (`ask_user_question`) → `tgc ask` con timeout alto.
const questionListener = (listeners.get("user-questions/request") ?? [])[0];
check(
  "registra el waterfall user-questions/request",
  typeof questionListener === "function",
);
autoStateFixture();
plugin.__internals.openTunnel({ agent, ctx, spawnImpl: fakeSpawn });
await tick(20);
lastAskChild = null;
const askRequest = {
  questions: [
    {
      id: "q1",
      question: "¿Despliego?",
      header: "Deploy",
      options: [{ label: "Sí" }, { label: "No" }],
    },
  ],
  agent,
  signal: new AbortController().signal,
};
const askPromise = questionListener(askRequest, () => "FALLBACK");
await tick(30);
check(
  "pregunta del agente → lanza tgc ask con timeout 24h",
  Array.isArray(lastSpawnArgs) &&
    lastSpawnArgs.includes("ask") &&
    lastSpawnArgs.includes("86400") &&
    lastAskChild !== null,
  JSON.stringify(lastSpawnArgs.slice(-8)),
);
lastAskChild.stdout.write(
  `${JSON.stringify({
    ok: true,
    status: "answered",
    responses: [{ label: "Sí", value: "0", text: null, status: "answered" }],
  })}\n`,
);
lastAskChild.emit("exit", 0, null);
const askBatch = await askPromise;
check(
  "respuesta de Telegram → batch de userQuestions",
  askBatch?.answers?.[0]?.id === "q1" && askBatch.answers[0].selected[0] === "Sí",
  JSON.stringify(askBatch),
);
closeTunnels();
plugin.__internals.clearAutoState("harness");
const fallbackAnswer = questionListener(askRequest, () => "FALLBACK");
check("sin túnel no intercepta la pregunta (fallback)", fallbackAnswer === "FALLBACK");

pluginLoaded.__internals.resetAutoBackoffForTests();
process.env.TGC_HOME = path.join(TMP, "tgc-home");
process.env.TGC_TUNNEL_AUTO_DELAY_MS = "3600000";

for (const dispose of effects) {
  try {
    dispose();
  } catch {
    /* ignorado */
  }
}
check("dispose desregistra el comando", registered[0].__disposed === true);

console.log(results.join("\n"));
console.log(`\nTOTAL=${results.length} FAIL=${failures}`);

try {
  fs.rmSync(TMP, { recursive: true, force: true });
} catch {
  /* limpieza best effort */
}
process.exit(failures === 0 ? 0 : 1);
