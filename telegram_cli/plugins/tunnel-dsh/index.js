/**
 * tgc tunnel — plugin Cordis para DeepSeek Harness.
 *
 * Espeja en Telegram la sesión del agente y deja que el owner escriba
 * instrucciones desde el móvil. Envoltorio fino sobre `tgc tunnel bridge`
 * (NDJSON por stdio): nunca debe romper el agente, todo se captura y se
 * registra en ~/.tgc/logs/tunnel-dsh.log.
 *
 * El instalador (`tgc plug-install tunnel-dsh`) sustituye __TGC_BIN__ por el
 * array JSON del ejecutable real; el plugin no depende del PATH.
 *
 * @module tgc-tunnel-dsh
 */
import { spawn as nodeSpawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import readline from "node:readline";

export const name = "tgc-tunnel";

/** Servicios Cordis que necesitamos: registro de comandos + eventos de agentes. */
export const inject = ["commands", "agents"];

/** Ejecutable `tgc` resuelto por el instalador (array JSON de argv). */
const TGC_BIN = __TGC_BIN__;

const AGENT = "dsh";
const COMMAND = "tgc-tunnel";
const LOG_NAME = "tunnel-dsh.log";
/** Source de los mensajes inyectados por el túnel (no se espejan de vuelta). */
const PROMPT_SOURCE = Object.freeze({ kind: "tgc-tunnel" });
const MAX_SUMMARY = 160;
const KILL_GRACE_MS = 1500;

// Auto-reconnect: estado persistente + respawn con backoff (ver README).
const AUTO_STATE_NAME = "tunnel-dsh-auto.json";
/** Ventana en la que un estado guardado sigue siendo reabrible al recargar. */
const AUTO_MAX_AGE_MS = 12 * 60 * 60 * 1000;
/** Reintentos por caída inesperada del bridge (no bucles infinitos). */
const AUTO_MAX_RETRIES = 3;
const AUTO_BACKOFF_MS = Object.freeze([1000, 3000, 8000]);
/** Delay tras cargar/recargar el plugin para dejar asentar los servicios. */
const AUTO_OPEN_DELAY_MS = 2000;
/** Cada cuánto se comprueba que la sesión del túnel siga existiendo. */
const SESSION_WATCH_MS_DEFAULT = 15000;

/** Túneles abiertos por este plugin, indexados por id de sesión. */
const tunnels = new Map();

/** Respawns pendientes por sesión (timer), para poder cancelarlos. */
const pendingRespawns = new Map();
/** Timer del auto-open al cargar; se cancela al descargar el plugin. */
let autoOpenTimer = null;
let cancelAutoOpenWait = null;
/** `true` mientras el plugin se está descargando (no reabrir nada). */
let disposing = false;
/** Backoff efectivo; inyectable desde el harness de pruebas. */
let autoBackoffMs = [...AUTO_BACKOFF_MS];

/** `spawn` efectivo; inyectable desde el harness de pruebas. */
let defaultSpawn = nodeSpawn;

/** Hook interno de pruebas: sustituye `child_process.spawn` (no es API pública). */
export function __setSpawnForTests(fn) {
  defaultSpawn = typeof fn === "function" ? fn : nodeSpawn;
}

// ---------------------------------------------------------------------------
// Utilidades defensivas (nunca lanzan hacia el agente)
// ---------------------------------------------------------------------------
function tgcHome() {
  const raw = process.env.TGC_HOME;
  if (typeof raw === "string" && raw.trim()) return path.resolve(raw);
  return path.join(os.homedir(), ".tgc");
}

function log(line) {
  const text = String(line ?? "");
  try {
    const dir = path.join(tgcHome(), "logs");
    fs.mkdirSync(dir, { recursive: true });
    const file = path.join(dir, LOG_NAME);
    try {
      const stat = fs.statSync(file);
      if (stat.size > 5 * 1024 * 1024) fs.renameSync(file, `${file}.old`);
    } catch {
      /* sin log previo */
    }
    fs.appendFileSync(file, `${new Date().toISOString()} ${text}\n`, "utf8");
  } catch {
    /* el logging jamás debe romper el plugin */
  }
  if (process.env.TGC_TUNNEL_DEBUG) {
    try {
      console.error(`[tgc-tunnel] ${text}`);
    } catch {
      /* consola rota */
    }
  }
}

function describeError(error) {
  if (error instanceof Error) return error.message || error.name;
  return String(error);
}

function truncate(text, limit = MAX_SUMMARY) {
  const value = String(text ?? "").replace(/\s+/g, " ").trim();
  if (value.length <= limit) return value;
  return `${value.slice(0, Math.max(0, limit - 1))}…`;
}

function shortJson(value, limit = MAX_SUMMARY) {
  if (value === undefined || value === null) return "";
  if (typeof value === "string") return truncate(value, limit);
  try {
    return truncate(JSON.stringify(value), limit);
  } catch {
    return "";
  }
}

/** Parsea JSON si el valor es string (argumentos de herramientas). */
function parseJsonMaybe(value) {
  if (typeof value !== "string") return value ?? null;
  try {
    return JSON.parse(value);
  } catch {
    return null;
  }
}

// ---------------------------------------------------------------------------
// Auto-reconnect: interruptor, estado persistente y resolución de sesión
// ---------------------------------------------------------------------------
const _FALSE_VALUES = new Set(["0", "false", "no", "off", "disable", "disabled", "n"]);

/** `TGC_TUNNEL_AUTO=0|false|off|...` desactiva todo el auto-reopen. */
function autoEnabledByEnv() {
  const raw = process.env.TGC_TUNNEL_AUTO;
  if (raw === undefined || raw === null || String(raw).trim() === "") return true;
  return !_FALSE_VALUES.has(String(raw).trim().toLowerCase());
}

/** Delay de auto-open; `TGC_TUNNEL_AUTO_DELAY_MS` es un override de pruebas. */
function autoDelayMs() {
  const raw = Number(process.env.TGC_TUNNEL_AUTO_DELAY_MS);
  if (Number.isFinite(raw) && raw >= 0) return Math.min(60000, Math.floor(raw));
  return AUTO_OPEN_DELAY_MS;
}

/** Intervalo del watchdog de sesión; `TGC_TUNNEL_SESSION_WATCH_MS` (tests) lo ajusta. */
function sessionWatchMs() {
  const raw = Number(process.env.TGC_TUNNEL_SESSION_WATCH_MS);
  if (Number.isFinite(raw) && raw >= 0) return Math.min(300000, Math.floor(raw));
  return SESSION_WATCH_MS_DEFAULT;
}

function autoStatePath() {
  return path.join(tgcHome(), AUTO_STATE_NAME);
}

/** Lee el estado persistente; `null` si no hay, está corrupto o deshabilitado. */
function readAutoState() {
  try {
    const raw = fs.readFileSync(autoStatePath(), "utf8");
    const data = JSON.parse(raw);
    if (!data || typeof data !== "object") return null;
    if (data.enabled !== true) return null;
    if (typeof data.session !== "string" || !data.session.trim()) return null;
    return data;
  } catch {
    return null;
  }
}

/**
 * Escribe el estado de forma atómica y con permisos 0600 (nunca lanza).
 * Respeta `TGC_HOME`.
 */
function writeAutoState(fields) {
  const target = autoStatePath();
  const payload = {
    enabled: true,
    agent: AGENT,
    session: String(fields?.session ?? "").trim(),
    cwd: typeof fields?.cwd === "string" ? fields.cwd : "",
    title: typeof fields?.title === "string" ? fields.title : "",
    updated_at: new Date().toISOString(),
  };
  if (!payload.session) return null;
  const temp = `${target}.${process.pid}.${randomUUID()}.tmp`;
  try {
    fs.mkdirSync(path.dirname(target), { recursive: true, mode: 0o700 });
    fs.writeFileSync(temp, `${JSON.stringify(payload, null, 2)}\n`, { encoding: "utf8", mode: 0o600 });
    fs.renameSync(temp, target);
    try {
      fs.chmodSync(target, 0o600);
    } catch {
      /* Windows: el modo POSIX es best effort */
    }
    return payload;
  } catch (error) {
    log(`no pude guardar ${AUTO_STATE_NAME}: ${describeError(error)}`);
    try {
      fs.unlinkSync(temp);
    } catch {
      /* temporal ya borrado */
    }
    return null;
  }
}

/** Borra el estado (usuario cerró el túnel o auto desactivado). */
function clearAutoState(reason = "") {
  try {
    fs.unlinkSync(autoStatePath());
    log(`estado auto-reconnect borrado${reason ? ` (${reason})` : ""}`);
  } catch (error) {
    if (error?.code !== "ENOENT") {
      log(`no pude borrar ${AUTO_STATE_NAME}: ${describeError(error)}`);
    }
  }
}

/** Guarda el estado del túnel abierto (si el auto-reopen está habilitado). */
function recordAutoState({ agent, sessionId, cwd, title }) {
  if (!autoEnabledByEnv()) return null;
  const sid = String(sessionId || sessionIdOf(agent) || "").trim();
  if (!sid) return null;
  return writeAutoState({
    session: sid,
    cwd: cwd ?? cwdOf(agent),
    title: title ?? titleOf(agent, cwdOf(agent)),
  });
}

/** Estado persistente que corresponde a `sessionId` (y sigue vigente). */
function autoStateForSession(sessionId) {
  const saved = readAutoState();
  if (!saved) return null;
  const sid = String(sessionId ?? "").trim();
  if (sid && saved.session !== sid) return null;
  return saved;
}

/** ¿El estado guardado sigue dentro de la ventana de 12h? */
function autoStateFresh(saved) {
  const updated = Date.parse(String(saved?.updated_at ?? ""));
  if (!Number.isFinite(updated)) return false;
  return Date.now() - updated <= AUTO_MAX_AGE_MS;
}

/** Resuelve el handle del agente de una sesión con el servicio `agents`. */
function resolveAgentForSession(ctx, sessionId) {
  const wanted = String(sessionId ?? "").trim();
  if (!wanted) return null;
  const registry = serviceOf(ctx, "agents");
  if (!registry) return null;
  for (const method of ["get", "find", "resolve", "byId", "agent"]) {
    const fn = registry[method];
    if (typeof fn !== "function") continue;
    try {
      const candidate = fn.call(registry, wanted);
      if (candidate) {
        const sid = sessionIdOf(candidate);
        if (!sid || sid === wanted) return candidate;
      }
    } catch (error) {
      log(`agents.${method}(${wanted}) falló: ${describeError(error)}`);
    }
  }
  try {
    const items = registry.list?.() ?? [];
    if (Array.isArray(items)) {
      const found = items.find((item) => sessionIdOf(item) === wanted);
      if (found) return found;
    }
  } catch (error) {
    log(`agents.list() falló: ${describeError(error)}`);
  }
  return null;
}

function autoBackoffFor(attempt) {
  const index = Math.min(Math.max(0, Number(attempt) - 1), autoBackoffMs.length - 1);
  return Math.max(0, Number(autoBackoffMs[index]) || 0);
}

/**
 * ¿Sigue existiendo la sesión? `true`/`false` si el servicio `agents` puede
 * listar; `null` si no hay forma fiable de saberlo (no cerrar en ese caso).
 */
function sessionExists(ctx, sessionId) {
  const wanted = String(sessionId ?? "").trim();
  if (!wanted) return false;
  const registry = serviceOf(ctx, "agents");
  if (!registry || typeof registry.list !== "function") return null;
  try {
    const items = registry.list();
    if (!Array.isArray(items)) return null;
    return items.some((item) => sessionIdOf(item) === wanted);
  } catch (error) {
    log(`agents.list() falló al comprobar la sesión: ${describeError(error)}`);
    return null;
  }
}

function clearPendingRespawn(sessionId) {
  const timer = pendingRespawns.get(sessionId);
  if (timer !== undefined) {
    try {
      clearTimeout(timer);
    } catch {
      /* timer ya disparado */
    }
    pendingRespawns.delete(sessionId);
  }
}

function clearAllPendingRespawns() {
  for (const timer of pendingRespawns.values()) {
    try {
      clearTimeout(timer);
    } catch {
      /* timer ya disparado */
    }
  }
  pendingRespawns.clear();
}

function cancelAutoOpenTimer() {
  if (typeof cancelAutoOpenWait === "function") {
    cancelAutoOpenWait();
    return;
  }
  if (autoOpenTimer !== null) {
    try {
      clearTimeout(autoOpenTimer);
    } catch {
      /* timer ya disparado */
    }
    autoOpenTimer = null;
  }
}

/** Espera cancelable para el auto-open (no bloquea el descargado del plugin). */
function waitAutoOpen(ms) {
  return new Promise((resolve) => {
    const finish = (value) => {
      autoOpenTimer = null;
      cancelAutoOpenWait = null;
      resolve(value);
    };
    const timer = setTimeout(() => finish(true), Math.max(0, Number(ms) || 0));
    // Sin unref: el delay debe cumplirse aunque el plugin acabe de cargarse y
    // no haya más trabajo en el event loop (p. ej. una recarga silenciosa).
    autoOpenTimer = timer;
    cancelAutoOpenWait = () => {
      try {
        clearTimeout(timer);
      } catch {
        /* timer ya disparado */
      }
      finish(false);
    };
  });
}

/**
 * Reintenta abrir el bridge tras una caída inesperada (máx. 3 con backoff).
 * La sesión, cwd y título salen del handle del agente original.
 */
function scheduleAutoRespawn({ agent, ctx, spawnImpl, sessionId, attempt }) {
  const sid = String(sessionId ?? "").trim();
  if (!sid) return;
  clearPendingRespawn(sid);
  const delay = autoBackoffFor(attempt);
  log(`auto-reconnect: reintento ${attempt}/${AUTO_MAX_RETRIES} en ${delay}ms (sesión ${sid})`);
  const timer = setTimeout(() => {
    pendingRespawns.delete(sid);
    try {
      if (disposing) {
        log("auto-reconnect: plugin descargado; no reintento");
        return;
      }
      if (!autoEnabledByEnv()) {
        log("auto-reconnect: desactivado por TGC_TUNNEL_AUTO");
        return;
      }
      if (!autoStateForSession(sid)) {
        log("auto-reconnect: sin estado habilitado; no reintento");
        return;
      }
      for (const handle of tunnels.values()) {
        if (handle.sessionId === sid) {
          log("auto-reconnect: ya hay un túnel abierto; omitido");
          return;
        }
      }
      let opened;
      try {
        opened = openTunnel({ agent, ctx, spawnImpl, auto: true, respawnAttempt: attempt });
      } catch (error) {
        log(`auto-reconnect: falló el intento ${attempt}: ${describeError(error)}`);
        if (attempt < AUTO_MAX_RETRIES) {
          scheduleAutoRespawn({ agent, ctx, spawnImpl, sessionId: sid, attempt: attempt + 1 });
        }
        return;
      }
      recordAutoState({ agent, sessionId: sid, cwd: opened?.cwd, title: opened?.title });
      log(`auto-reconnect: túnel reabierto (intento ${attempt}/${AUTO_MAX_RETRIES}) sesión=${sid}`);
    } catch (error) {
      log(`auto-reconnect: error inesperado: ${describeError(error)}`);
    }
  }, delay);
  if (typeof timer?.unref === "function") timer.unref();
  pendingRespawns.set(sid, timer);
}

/**
 * Auto-open al cargar/recargar el plugin: si hay estado enabled y fresco (<12h),
 * resuelve la sesión con el servicio `agents` y reabre el túnel tras un delay.
 * Nunca lanza y nunca abre en el primer uso (sin estado).
 *
 * @returns {Promise<{opened: boolean, reason: string, handle?: object}>}
 */
async function attemptAutoOpen(options = {}) {
  const ctx = options.ctx;
  const spawnImpl = options.spawnImpl ?? defaultSpawn;
  if (disposing) return { opened: false, reason: "disposing" };
  if (!autoEnabledByEnv()) return { opened: false, reason: "disabled" };
  const saved = readAutoState();
  if (!saved) return { opened: false, reason: "no-state" };
  if (!autoStateFresh(saved)) {
    clearAutoState("estado >12h");
    return { opened: false, reason: "stale" };
  }
  const sessionId = String(saved.session).trim();
  const wait = await waitAutoOpen(options.delayMs ?? autoDelayMs());
  if (!wait) return { opened: false, reason: "cancelled" };
  if (disposing) return { opened: false, reason: "disposing" };
  if (!autoEnabledByEnv()) return { opened: false, reason: "disabled" };
  if (!autoStateForSession(sessionId)) return { opened: false, reason: "state-cleared" };
  for (const handle of tunnels.values()) {
    if (handle.sessionId === sessionId) return { opened: false, reason: "already-open" };
  }
  const agent = resolveAgentForSession(ctx, sessionId);
  if (!agent) {
    log(`auto-open: no pude resolver la sesión ${sessionId} con el servicio agents; no abro`);
    return { opened: false, reason: "no-agent" };
  }
  try {
    const handle = openTunnel({ agent, ctx, spawnImpl, auto: true });
    recordAutoState({
      agent,
      sessionId,
      cwd: handle?.cwd ?? saved.cwd,
      title: handle?.title ?? saved.title,
    });
    log(`auto-open: túnel reabierto para sesión ${sessionId} tras recargar el plugin`);
    return { opened: true, reason: "opened", handle };
  } catch (error) {
    log(`auto-open: no pude reabrir la sesión ${sessionId}: ${describeError(error)}`);
    return { opened: false, reason: "open-failed", error };
  }
}

// ---------------------------------------------------------------------------
// Helpers de sesión / agente (la API de DSH cambia entre versiones)
// ---------------------------------------------------------------------------
export function sessionIdOf(agent) {
  const candidates = [
    agent?.id,
    agent?.sessionId,
    agent?.session?.id,
    agent?.session?.header?.id,
  ];
  for (const candidate of candidates) {
    if (typeof candidate === "string" && candidate.trim()) return candidate.trim();
  }
  return "";
}

function titleOf(agent, cwd) {
  const session = agent?.session;
  const rawId = session?.header?.id;
  const shortId = typeof rawId === "string" && rawId
    ? (rawId.startsWith("session-") ? rawId.slice("session-".length, "session-".length + 8) : rawId.slice(0, 8))
    : "";
  const candidates = [
    session?.title,
    session?.header?.title,
    agent?.title,
    shortId ? `sesión ${shortId}` : "",
    cwd ? path.basename(cwd) : "",
  ];
  for (const candidate of candidates) {
    if (typeof candidate === "string" && candidate.trim()) return truncate(candidate, 120);
  }
  return "DeepSeek Harness";
}

function cwdOf(agent) {
  const candidates = [
    agent?.cwd,
    agent?.session?.cwd,
    agent?.session?.header?.cwd,
    agent?.session?.header?.workingDirectory,
    process.cwd(),
  ];
  for (const candidate of candidates) {
    if (typeof candidate === "string" && candidate.trim()) return candidate;
  }
  return process.cwd();
}

/** Extrae el texto plano de un mensaje (`content` puede ser string o bloques). */
function textOfMessage(value) {
  if (value === undefined || value === null) return "";
  const message = value.message ?? value;
  const content = message?.content ?? value?.content;
  if (typeof content === "string") return content;
  if (Array.isArray(content)) {
    return content
      .filter((block) => block && block.type === "text" && typeof block.text === "string")
      .map((block) => block.text)
      .join("");
  }
  if (typeof message?.text === "string") return message.text;
  return "";
}

function sourceKindOf(value) {
  const source = value?.source ?? value?.message?.source;
  return typeof source?.kind === "string" ? source.kind : "";
}

/** Resume los argumentos de una herramienta en una línea corta. */
function summarizeTool(name, args) {
  if (typeof args === "string" && args.trim()) return truncate(args);
  if (!args || typeof args !== "object") return "";
  const keys = [
    "command",
    "cmd",
    "file_path",
    "filePath",
    "path",
    "pattern",
    "query",
    "description",
    "url",
    "script",
    "code",
  ];
  for (const key of keys) {
    const value = args[key];
    if (typeof value === "string" && value.trim()) return truncate(value);
  }
  return shortJson(args);
}

function summarizeToolResult(data) {
  const error = data?.error;
  if (error) {
    const code = error?.code ?? error?.name ?? "";
    const message = error?.message ?? "";
    const summary = [code, message].filter(Boolean).join(": ");
    if (summary) return truncate(summary);
  }
  const message = data?.message;
  const content = message?.content ?? data?.content;
  if (Array.isArray(content)) {
    const text = content
      .filter((block) => block && typeof block.text === "string")
      .map((block) => block.text)
      .join(" ");
    if (text.trim()) return truncate(text);
  } else if (typeof content === "string" && content.trim()) {
    return truncate(content);
  }
  return "";
}

// ---------------------------------------------------------------------------
// Comandos del harness (v1.4): /models, /sessions, /compact, /commands y /h
// ---------------------------------------------------------------------------
const MAX_MODEL_ROWS = 60;
const COMMAND_TIMEOUT_MS = 60000;
const HARNESS_COMMANDS = Object.freeze({
  "/models": "models",
  "/model": "models",
  "/modelos": "models",
  "/sessions": "sessions",
  "/sesiones": "sessions",
  "/compact": "compact",
  "/compactar": "compact",
  "/commands": "commands",
  "/comandos": "commands",
});
const HARNESS_PASSTHROUGH = new Set(["/h", "/harness"]);

function commandHelpText() {
  return [
    "🛰️ Comandos del harness disponibles desde este túnel:",
    "/models — lista los modelos; /models N o /models provider/model cambia",
    "/sessions — sesiones vivas del harness",
    "/compact — compacta la conversación actual",
    "/commands — comandos humanos registrados en el harness",
    "/h <comando> — ejecuta cualquier comando del harness (p. ej. /h /goal)",
  ].join("\n");
}

/** Servicio Cordis opcional (``llm``, ``compaction``, ``sessionTitle``...). */
function serviceOf(ctx, name) {
  try {
    const service = ctx?.get?.(name);
    if (service) return service;
  } catch {
    /* servicio no montado */
  }
  try {
    return ctx?.[name] ?? null;
  } catch {
    return null;
  }
}

function shortSessionId(value) {
  const text = String(value ?? "").trim();
  if (!text) return "?";
  return text.startsWith("session-") ? text.slice("session-".length, "session-".length + 8) : text.slice(0, 8);
}

function providerId(info) {
  if (typeof info === "string") return info.trim();
  for (const key of ["provider", "id", "name"]) {
    const value = info?.[key];
    if (typeof value === "string" && value.trim()) return value.trim();
  }
  return "";
}

function modelId(info) {
  if (typeof info === "string") return info.trim();
  for (const key of ["model", "id", "name"]) {
    const value = info?.[key];
    if (typeof value === "string" && value.trim()) return value.trim();
  }
  return "";
}

function currentSelectionOf(agent) {
  try {
    const selection = agent?.model?.current?.();
    if (selection && typeof selection === "object") {
      return {
        provider: String(selection.provider ?? ""),
        model: String(selection.model ?? ""),
      };
    }
  } catch (error) {
    log(`no pude leer el modelo actual: ${describeError(error)}`);
  }
  return { provider: "", model: "" };
}

function sessionStatusOf(agent) {
  for (const candidate of [agent?.status, agent?.phase, agent?.state]) {
    if (typeof candidate === "string" && candidate.trim()) return candidate.trim();
    if (candidate && typeof candidate === "object") {
      for (const key of ["status", "state", "phase"]) {
        const value = candidate[key];
        if (typeof value === "string" && value.trim()) return value.trim();
      }
    }
  }
  return "";
}

function sessionTitleOf(ctx, agent) {
  const titles = serviceOf(ctx, "sessionTitle");
  try {
    const snapshot = titles?.get?.(agent?.session);
    if (snapshot) {
      for (const key of ["title", "value", "text"]) {
        const value = snapshot[key];
        if (typeof value === "string" && value.trim()) return value.trim();
      }
    }
  } catch (error) {
    log(`no pude leer el título de la sesión: ${describeError(error)}`);
  }
  return "";
}

function sessionCwdOf(agent) {
  for (const candidate of [
    agent?.cwd,
    agent?.session?.header?.cwd,
    agent?.session?.header?.workingDirectory,
  ]) {
    if (typeof candidate === "string" && candidate.trim()) return candidate.trim();
  }
  return "";
}

async function collectModels(ctx) {
  const llm = serviceOf(ctx, "llm");
  if (!llm) return { error: "el servicio `llm` no está disponible en este perfil" };
  let providers = [];
  try {
    providers = await llm.listProviders?.();
  } catch (error) {
    return { error: `no pude listar proveedores: ${describeError(error)}` };
  }
  if (!Array.isArray(providers)) providers = [];
  const rows = [];
  for (const info of providers) {
    const provider = providerId(info);
    if (!provider) continue;
    let models = Array.isArray(info?.models) ? info.models : [];
    if (!models.length && typeof llm.listModels === "function") {
      try {
        models = await llm.listModels(provider);
      } catch (error) {
        log(`listModels(${provider}) falló: ${describeError(error)}`);
        models = [];
      }
    }
    for (const model of Array.isArray(models) ? models : []) {
      const id = modelId(model);
      if (id) rows.push({ provider, model: id });
    }
  }
  return { rows };
}

async function modelsCommand(state, ctx, agent, args) {
  const collected = await collectModels(ctx);
  if (collected.error) return { ok: false, text: `⚠️ ${collected.error}` };
  const rows = collected.rows;
  if (!rows.length) return { ok: false, text: "No hay modelos disponibles." };
  state.models = rows;
  const current = currentSelectionOf(agent);
  const raw = String(args ?? "").trim();
  if (!raw) {
    const shown = rows.slice(0, MAX_MODEL_ROWS);
    const lines = shown.map((row, index) => {
      const mark = row.provider === current.provider && row.model === current.model ? " ← actual" : "";
      return `${index + 1}. ${row.provider}/${row.model}${mark}`;
    });
    let text = `🧠 Modelos (${rows.length}):\n${lines.join("\n")}`;
    if (rows.length > shown.length) {
      text += `\n… y ${rows.length - shown.length} más; usá /models provider/model.`;
    }
    text += "\nCambiá con /models N o /models provider/model.";
    return { ok: true, text };
  }
  let target = null;
  if (/^\d+$/.test(raw)) {
    const index = Number(raw);
    if (index >= 1 && index <= rows.length) target = rows[index - 1];
  }
  if (!target && raw.includes("/")) {
    const [provider, ...rest] = raw.split("/");
    const model = rest.join("/").trim();
    target = rows.find((row) => row.provider === provider.trim() && row.model === model) ?? null;
  }
  if (!target) {
    const parts = raw.split(/\s+/).filter(Boolean);
    if (parts.length >= 2) {
      target = rows.find((row) => row.provider === parts[0] && row.model === parts[1]) ?? null;
    }
  }
  if (!target) {
    return { ok: false, text: "No encontré ese modelo; usá /models para ver la lista." };
  }
  const selection = agent?.model;
  if (!selection || typeof selection.select !== "function") {
    return { ok: false, text: "Este agente no permite cambiar de modelo." };
  }
  const llm = serviceOf(ctx, "llm");
  try {
    if (llm && typeof llm.resolveCallConfig === "function") {
      // Misma validación que la UI antes de tocar la sesión.
      await llm.resolveCallConfig({ provider: target.provider, model: target.model });
    }
  } catch (error) {
    return { ok: false, text: `El modelo no está disponible: ${describeError(error)}` };
  }
  try {
    await selection.select({ provider: target.provider, model: target.model });
  } catch (error) {
    return { ok: false, text: `No pude cambiar el modelo: ${describeError(error)}` };
  }
  return { ok: true, text: `✅ Modelo: ${target.provider}/${target.model}` };
}

function sessionsCommand(state, ctx, agent) {
  const registry = serviceOf(ctx, "agents");
  let agents = [];
  try {
    agents = registry?.list?.() ?? [];
  } catch (error) {
    return { ok: false, text: `No pude listar sesiones: ${describeError(error)}` };
  }
  if (!Array.isArray(agents) || !agents.length) {
    return { ok: true, text: "No hay sesiones vivas en el harness." };
  }
  const lines = agents.map((item, index) => {
    const sid = sessionIdOf(item) || "?";
    const cwd = sessionCwdOf(item);
    const base = cwd ? path.basename(cwd) : "";
    const title = sessionTitleOf(ctx, item) || base || "sesión";
    const status = sessionStatusOf(item);
    const icon =
      status === "running" || status === "busy" ? "⏳" : status === "idle" ? "💤" : "•";
    const current = sid === state.sessionId ? " ← este túnel" : "";
    return `${index + 1}. ${shortSessionId(sid)} · ${truncate(title, 48)} · ${icon}${current}`;
  });
  return {
    ok: true,
    text: `🗂️ Sesiones vivas (${agents.length}):\n${lines.join("\n")}\n\nAbrí /tgc-tunnel en otra sesión para espejarla.`,
  };
}

async function compactCommand(ctx, agent) {
  // En los perfiles web/desktop el motor de compactación vive aislado en el
  // preset del agente: el comando `/compact` del propio harness es la vía fiable.
  const registry = serviceOf(ctx, "commands");
  if (registry && typeof registry.execute === "function") {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), COMMAND_TIMEOUT_MS);
    if (typeof timer?.unref === "function") timer.unref();
    try {
      const executed = await registry.execute(agent, "/compact", [], controller.signal);
      if (executed) return formatCommandExecution(executed);
    } catch (error) {
      if (controller.signal.aborted) {
        return { ok: false, text: "La compactación tardó demasiado y se canceló." };
      }
      return { ok: false, text: `No se pudo compactar: ${describeError(error)}` };
    } finally {
      clearTimeout(timer);
    }
  }
  const compaction = serviceOf(ctx, "compaction");
  if (!compaction || typeof compaction.compactNow !== "function") {
    return {
      ok: false,
      text:
        "La compactación no está habilitada en este perfil de DeepSeek Harness " +
        "(no hay comando /compact ni servicio `compaction`); no hay nada que ejecutar.",
    };
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), COMMAND_TIMEOUT_MS);
  if (typeof timer?.unref === "function") timer.unref();
  try {
    const result = await compaction.compactNow(agent, controller.signal);
    if (result == null) return { ok: true, text: "No hay historial compactable todavía." };
    const count = Array.isArray(result.shadowedSeqs)
      ? result.shadowedSeqs.length
      : Number(result.shadowedCount ?? 0);
    const tokens = Number(result.shadowedTokenCount ?? 0);
    return { ok: true, text: `🧹 Compactado: ${count} elementos (~${tokens} tokens).` };
  } catch (error) {
    if (controller.signal.aborted) {
      return { ok: false, text: "La compactación tardó demasiado y se canceló." };
    }
    return { ok: false, text: `No se pudo compactar: ${describeError(error)}` };
  } finally {
    clearTimeout(timer);
  }
}

function listHarnessCommands(ctx, agent) {
  const registry = serviceOf(ctx, "commands");
  let items = [];
  try {
    items = registry?.list?.(agent) ?? [];
  } catch (error) {
    return { ok: false, text: `No pude listar comandos: ${describeError(error)}` };
  }
  if (!Array.isArray(items) || !items.length) {
    return { ok: true, text: "No hay comandos humanos registrados en este perfil." };
  }
  const lines = items
    .filter((item) => item && typeof item.name === "string" && item.name.trim())
    .map((item) => {
      const description = truncate(item.description ?? "", 90);
      return `/${item.name}${description ? ` — ${description}` : ""}`;
    });
  return { ok: true, text: `⌨️ Comandos del harness:\n${lines.join("\n")}` };
}

/** Normaliza el `CommandExecution` del harness a `{ok, text}`. */
function formatCommandExecution(executed) {
  const result =
    executed?.result && typeof executed.result === "object" ? executed.result : executed;
  const kind =
    typeof result?.kind === "string" ? result.kind : result?.ok === false ? "error" : "success";
  const text = typeof result?.text === "string" ? result.text.trim() : "";
  return {
    ok: kind !== "error",
    text: text || (kind === "error" ? "El comando falló." : "Comando ejecutado."),
  };
}

async function runRegisteredCommand(ctx, agent, line) {
  const registry = serviceOf(ctx, "commands");
  if (!registry || typeof registry.execute !== "function") {
    return { ok: false, text: "El registro de comandos del harness no está disponible." };
  }
  const normalized = String(line ?? "").trim();
  if (!normalized) return { ok: false, text: commandHelpText() };
  const full = normalized.startsWith("/") ? normalized : `/${normalized}`;
  if (/^\/tgc-tunnel\b/i.test(full)) {
    return {
      ok: false,
      text: "Ese comando controla el propio túnel; usá /tgc-detach o /tgc-help.",
    };
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), COMMAND_TIMEOUT_MS);
  if (typeof timer?.unref === "function") timer.unref();
  try {
    const executed = await registry.execute(agent, full, [], controller.signal);
    if (!executed) {
      const name = full.split(/\s+/)[0];
      return {
        ok: false,
        text: `El harness no conoce el comando ${name}. Probá /commands para ver los disponibles.`,
      };
    }
    return formatCommandExecution(executed);
  } catch (error) {
    if (controller.signal.aborted) {
      return { ok: false, text: "El comando tardó demasiado y se canceló." };
    }
    return { ok: false, text: `El comando falló: ${describeError(error)}` };
  } finally {
    clearTimeout(timer);
  }
}

/** Ejecuta una línea de comando del harness para el túnel (nunca lanza). */
async function runHarnessCommand({ ctx, agent, state, line }) {
  const raw = String(line ?? "").trim();
  if (!raw) return { ok: true, text: commandHelpText() };
  const head = raw.split(/\s+/)[0].toLowerCase();
  const args = raw.slice(head.length).trim();
  if (HARNESS_PASSTHROUGH.has(head)) {
    if (!args) return { ok: true, text: commandHelpText() };
    return runRegisteredCommand(ctx, agent, args);
  }
  const alias = HARNESS_COMMANDS[head];
  try {
    switch (alias) {
      case "models":
        return await modelsCommand(state, ctx, agent, args);
      case "sessions":
        return sessionsCommand(state, ctx, agent);
      case "compact":
        return await compactCommand(ctx, agent);
      case "commands":
        return listHarnessCommands(ctx, agent);
      default:
        break;
    }
    if (raw.startsWith("/")) {
      const registry = serviceOf(ctx, "commands");
      const name = raw.split(/\s+/)[0].replace(/^\//, "");
      let known = false;
      try {
        known = Boolean(registry?.find?.(agent, name));
      } catch {
        known = false;
      }
      if (known) return await runRegisteredCommand(ctx, agent, raw);
      return {
        ok: false,
        text: `El harness no conoce el comando /${name}.\n${commandHelpText()}`,
      };
    }
    return { ok: false, text: `No reconozco «${truncate(raw, 60)}».\n${commandHelpText()}` };
  } catch (error) {
    log(`comando del harness falló (${head}): ${describeError(error)}`);
    return { ok: false, text: `El comando falló: ${describeError(error)}` };
  }
}

// ---------------------------------------------------------------------------
// Adjuntos (v1.5): media del owner → followup, y archivos del agente → Telegram
// ---------------------------------------------------------------------------
const MAX_INBOUND_FILES = 10;
const MAX_MEDIA_OUT_PER_EVENT = 5;

const MEDIA_KIND_LABEL = Object.freeze({
  photo: "foto",
  video: "vídeo",
  audio: "audio",
  voice: "nota de voz",
  animation: "gif",
  document: "archivo",
  image: "imagen",
  file: "archivo",
});

function formatBytes(value) {
  const bytes = Number(value ?? 0);
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB"];
  let size = bytes / 1024;
  let index = 0;
  while (size >= 1024 && index < units.length - 1) {
    size /= 1024;
    index += 1;
  }
  return `${size >= 10 ? Math.round(size) : size.toFixed(1)} ${units[index]}`;
}

/** Detecta PNG/JPEG/WebP/GIF por bytes (DSH exige que el mediaType coincida). */
function sniffImageMediaType(buffer) {
  if (!buffer || buffer.length < 12) return "";
  if (buffer[0] === 0x89 && buffer[1] === 0x50 && buffer[2] === 0x4e && buffer[3] === 0x47) {
    return "image/png";
  }
  if (buffer[0] === 0xff && buffer[1] === 0xd8 && buffer[2] === 0xff) return "image/jpeg";
  const riff = buffer.subarray(0, 4).toString("ascii");
  const webp = buffer.subarray(8, 12).toString("ascii");
  if (riff === "RIFF" && webp === "WEBP") return "image/webp";
  const gif = buffer.subarray(0, 6).toString("ascii");
  if (gif === "GIF87a" || gif === "GIF89a") return "image/gif";
  return "";
}

function kindFromFilename(name) {
  const ext = String(name ?? "").toLowerCase().split(".").pop() ?? "";
  if (["jpg", "jpeg", "png", "webp", "gif"].includes(ext)) return "image";
  if (["mp4", "mov", "webm", "mkv", "m4v"].includes(ext)) return "video";
  if (["mp3", "m4a", "ogg", "opus", "wav", "flac", "aac"].includes(ext)) return "audio";
  return "file";
}

function mediaTempDir() {
  const dir = path.join(tgcHome(), "tunnels", "media");
  fs.mkdirSync(dir, { recursive: true });
  return dir;
}

function tempMediaPath(name, mediaType) {
  const byType =
    { "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif" }[
      String(mediaType ?? "")
    ];
  const extension = byType || path.extname(String(name ?? "")) || ".bin";
  return path.join(mediaTempDir(), `${Date.now()}-${randomUUID()}${extension}`);
}

/** Lee solo la cabecera para detectar imágenes sin cargar el archivo entero. */
function sniffImageFile(filePath) {
  let fd;
  try {
    fd = fs.openSync(filePath, "r");
    const header = Buffer.alloc(16);
    const read = fs.readSync(fd, header, 0, header.length, 0);
    return sniffImageMediaType(header.subarray(0, read));
  } catch (error) {
    log(`no pude leer la cabecera de ${filePath}: ${describeError(error)}`);
    return "";
  } finally {
    if (fd !== undefined) {
      try {
        fs.closeSync(fd);
      } catch {
        /* descriptor ya cerrado */
      }
    }
  }
}

/** Serializa la admisión de imágenes por agente (como hace el runtime). */
async function withImageAdmission(ctx, agent, operation) {
  const agents = serviceOf(ctx, "agents");
  if (agents && typeof agents.serializeImageAdmission === "function") {
    try {
      return await agents.serializeImageAdmission(agent, operation);
    } catch (error) {
      log(`serializeImageAdmission falló: ${describeError(error)}`);
    }
  }
  return await operation();
}

/** Limpia adjuntos temporales de más de un día (best effort). */
function pruneMediaTemp() {
  try {
    const dir = path.join(tgcHome(), "tunnels", "media");
    if (!fs.existsSync(dir)) return;
    const cutoff = Date.now() - 24 * 60 * 60 * 1000;
    for (const entry of fs.readdirSync(dir)) {
      const full = path.join(dir, entry);
      try {
        if (fs.statSync(full).mtimeMs < cutoff) fs.unlinkSync(full);
      } catch {
        /* archivo en uso o ya borrado */
      }
    }
  } catch {
    /* limpieza best effort */
  }
}

/** Texto de respaldo cuando el harness no acepta bloques nativos de adjunto. */
function fallbackMediaText(files, caption) {
  const lines = [];
  if (caption) lines.push(caption);
  lines.push("📎 Adjuntos recibidos desde Telegram (leelos con tus herramientas de archivos):");
  for (const file of files) {
    lines.push(`- ${file.kind} ${file.name} (${formatBytes(file.size)}): ${file.path}`);
  }
  return lines.join("\n");
}

/**
 * Convierte adjuntos descargados en bloques de contenido del harness.
 * Si el servicio `attachments` no existe, devuelve texto con las rutas.
 */
async function buildInboundContent(ctx, files, caption) {
  const attachments = serviceOf(ctx, "attachments");
  const content = [];
  const leftovers = [];
  if (attachments && typeof attachments.saveImages === "function") {
    for (const file of files) {
      const isAnimation = String(file.kind ?? "").toLowerCase() === "animation";
      const mediaType = isAnimation ? "" : sniffImageFile(file.path);
      if (mediaType) {
        let bytes;
        try {
          bytes = new Uint8Array(fs.readFileSync(file.path));
        } catch (error) {
          log(`no pude leer el adjunto ${file.name}: ${describeError(error)}`);
          leftovers.push(file);
          continue;
        }
        try {
          const refs = await attachments.saveImages([
            { data: bytes, mediaType, ...(file.name ? { name: file.name } : {}) },
          ]);
          const ref = Array.isArray(refs) ? refs[0] : refs;
          if (ref) {
            content.push({ type: "image", attachment: ref });
            continue;
          }
        } catch (error) {
          log(`saveImages falló para ${file.name}: ${describeError(error)}`);
        }
        if (typeof attachments.saveFile === "function") {
          try {
            const ref = await attachments.saveFile({
              data: bytes,
              ...(file.name ? { name: file.name } : {}),
            });
            if (ref) {
              content.push({ type: "file", attachment: ref });
              continue;
            }
          } catch (error) {
            log(`saveFile falló para ${file.name}: ${describeError(error)}`);
          }
        }
        leftovers.push(file);
        continue;
      }
      // Archivos no-imagen: streaming a disco sin cargarlos en memoria.
      if (typeof attachments.saveFileStream === "function") {
        try {
          const ref = await attachments.saveFileStream({
            data: fs.createReadStream(file.path),
            ...(file.name ? { name: file.name } : {}),
          });
          if (ref) {
            content.push({ type: "file", attachment: ref });
            continue;
          }
        } catch (error) {
          log(`saveFileStream falló para ${file.name}: ${describeError(error)}`);
        }
      }
      if (typeof attachments.saveFile === "function") {
        try {
          const bytes = new Uint8Array(fs.readFileSync(file.path));
          const ref = await attachments.saveFile({
            data: bytes,
            ...(file.name ? { name: file.name } : {}),
          });
          if (ref) {
            content.push({ type: "file", attachment: ref });
            continue;
          }
        } catch (error) {
          log(`saveFile falló para ${file.name}: ${describeError(error)}`);
        }
      }
      leftovers.push(file);
    }
  } else {
    leftovers.push(...files);
  }
  const textLines = [];
  if (caption) textLines.push(caption);
  if (leftovers.length) {
    textLines.push("📎 Adjuntos recibidos desde Telegram (leelos con tus herramientas de archivos):");
    for (const file of leftovers) {
      textLines.push(`- ${file.kind} ${file.name} (${formatBytes(file.size)}): ${file.path}`);
    }
  } else if (files.length) {
    textLines.push(`📎 Adjuntos desde Telegram: ${files.map((file) => file.name).join(", ")}`);
  }
  if (textLines.length) content.unshift({ type: "text", text: textLines.join("\n") });
  return content;
}

/** Inyecta los adjuntos del owner en la sesión (con fallback a solo texto). */
async function ingestMedia({ ctx, agent, message }) {
  const files = (Array.isArray(message?.files) ? message.files : [])
    .filter((file) => file && typeof file.path === "string" && file.path.trim())
    .slice(0, MAX_INBOUND_FILES);
  if (!files.length) return { ok: false, note: "⚠️ Adjunto sin ruta local." };
  const caption = String(message?.caption ?? "").trim();
  pruneMediaTemp();
  let content = await withImageAdmission(ctx, agent, () =>
    buildInboundContent(ctx, files, caption),
  );
  try {
    await agent.followup?.({
      id: randomUUID(),
      role: "user",
      content,
      source: { ...PROMPT_SOURCE },
    });
  } catch (error) {
    log(`followup con adjuntos falló, reintento como texto: ${describeError(error)}`);
    await agent.followup?.({
      id: randomUUID(),
      role: "user",
      content: [{ type: "text", text: fallbackMediaText(files, caption) }],
      source: { ...PROMPT_SOURCE },
    });
  }
  const labels = files
    .map(
      (file) =>
        `${file.name} (${MEDIA_KIND_LABEL[file.kind] ?? file.kind}, ${formatBytes(file.size)})`,
    )
    .join(", ");
  return { ok: true, note: `📎 Recibí: ${labels}` };
}

/** Copia a disco una imagen del historial cuando el backend no expone ruta. */
async function materializeImage(ctx, attachments, ref) {
  if (attachments && typeof attachments.readImage === "function") {
    try {
      const stored = await attachments.readImage(ref);
      const data = stored?.data;
      if (data) {
        const target = tempMediaPath(
          stored?.ref?.name,
          stored?.ref?.mediaType ?? ref?.mediaType,
        );
        fs.writeFileSync(target, Buffer.from(data));
        return target;
      }
    } catch (error) {
      log(`no pude leer la imagen ${ref?.attachmentId}: ${describeError(error)}`);
    }
  }
  try {
    const hostPath = attachments?.imageHostPath?.(ref);
    if (typeof hostPath === "string" && hostPath.trim()) return hostPath;
  } catch (error) {
    log(`imageHostPath falló: ${describeError(error)}`);
  }
  return "";
}

/** Copia a disco un archivo del historial cuando el backend no expone ruta. */
async function materializeFile(ctx, attachments, ref) {
  try {
    const hostPath = attachments?.fileHostPath?.(ref);
    if (typeof hostPath === "string" && hostPath.trim()) return hostPath;
  } catch (error) {
    log(`fileHostPath falló: ${describeError(error)}`);
  }
  if (!attachments || typeof attachments.readFileStream !== "function") return "";
  try {
    const target = tempMediaPath(ref?.name, "");
    const handle = fs.createWriteStream(target);
    for await (const chunk of attachments.readFileStream(ref)) {
      if (!handle.write(Buffer.from(chunk))) {
        await new Promise((resolve) => handle.once("drain", resolve));
      }
    }
    await new Promise((resolve, reject) => {
      handle.end((error) => (error ? reject(error) : resolve()));
    });
    return target;
  } catch (error) {
    log(`no pude materializar el archivo ${ref?.attachmentId}: ${describeError(error)}`);
    return "";
  }
}

/** Eventos `media_out` para los adjuntos de un mensaje/resultado del agente. */
async function mediaOutEvents(ctx, content) {
  const attachments = serviceOf(ctx, "attachments");
  if (!attachments || !Array.isArray(content)) return [];
  const events = [];
  for (const block of content) {
    if (!block || typeof block !== "object" || !block.attachment) continue;
    if (events.length >= MAX_MEDIA_OUT_PER_EVENT) break;
    if (block.type === "image") {
      const target = await materializeImage(ctx, attachments, block.attachment);
      if (target) events.push({ type: "media_out", path: target, kind: "image" });
    } else if (block.type === "file") {
      const target = await materializeFile(ctx, attachments, block.attachment);
      if (target) {
        events.push({
          type: "media_out",
          path: target,
          kind: kindFromFilename(block.attachment?.name),
          ...(block.attachment?.name ? { name: block.attachment.name } : {}),
        });
      }
    }
  }
  return events;
}

/** Windows: un `.cmd`/`.bat` necesita `cmd.exe`; el resto se lanza directo. */
function spawnTunnelBridge(spawnImpl, bin, args) {
  const executable = Array.isArray(bin) && bin.length > 0 ? String(bin[0]) : "";
  const prefix = Array.isArray(bin) ? bin.slice(1).map(String) : [];
  const argv = [...prefix, ...args.map(String)];
  const needsShell = process.platform === "win32" && /\.(cmd|bat)$/i.test(executable);
  const options = {
    stdio: ["pipe", "pipe", "pipe"],
    windowsHide: true,
    env: { ...process.env },
  };
  if (needsShell) {
    // `spawn(..., {shell:true})` concatena argv sin comillas y rompe rutas con
    // espacios; pasar por `cmd.exe /d /c` deja que Node cite cada argumento.
    const comspec = process.env.ComSpec || "cmd.exe";
    return spawnImpl(comspec, ["/d", "/c", executable, ...argv], options);
  }
  return spawnImpl(executable, argv, options);
}

// ---------------------------------------------------------------------------
// Túnel: lanza el bridge y traduce eventos ↔ NDJSON
// ---------------------------------------------------------------------------
/**
 * Abre un túnel para `agent`.
 *
 * @param {object} options
 * @param {object} options.agent - handle del agente DSH ({id?, session?}).
 * @param {object} options.ctx - contexto Cordis (para suscribirse a eventos).
 * @param {Map<string, object>} [options.registry] - mapa de túneles abiertos.
 * @param {Function} [options.spawnImpl] - inyectable para tests.
 * @returns {object} handle con `close(reason)` y datos del túnel.
 */
export function openTunnel(options) {
  const agent = options?.agent;
  const ctx = options?.ctx;
  const registry = options?.registry ?? tunnels;
  const spawnImpl = options?.spawnImpl ?? defaultSpawn;
  const sessionId = sessionIdOf(agent);
  if (!sessionId) throw new Error("no se pudo resolver el id de la sesión del agente");
  if (!Array.isArray(TGC_BIN) || TGC_BIN.length === 0) {
    throw new Error("binario de tgc no configurado (reinstala con tgc plug-install tunnel-dsh)");
  }

  const cwd = cwdOf(agent);
  const title = titleOf(agent, cwd);
  const safeTitle = String(title).replace(/[%&|<>^"\r\n]/g, " ").replace(/\s+/g, " ").trim();
  const args = ["tunnel", "bridge", "--agent", AGENT, "--session", sessionId];
  if (safeTitle) args.push("--title", safeTitle);
  if (cwd) args.push("--cwd", cwd);

  // Si el usuario reabre mientras hay un respawn pendiente, gana el manual.
  clearPendingRespawn(sessionId);
  log(`abriendo bridge: ${Array.isArray(TGC_BIN) ? TGC_BIN.join(" ") : String(TGC_BIN)} ${args.join(" ")}`);
  const child = spawnTunnelBridge(spawnImpl, TGC_BIN, args);
  if (!child || !child.stdin) throw new Error("no se pudo lanzar `tgc tunnel bridge`");

  const state = {
    sessionId,
    title,
    cwd,
    child,
    agent,
    ctx,
    spawnImpl,
    /** Auto-reconnect habilitado para este handle (los tests pueden apagarlo). */
    auto: options?.auto !== false,
    /** Reintentos ya consumidos por caídas previas de esta cadena. */
    respawnAttempt: Math.max(0, Number(options?.respawnAttempt ?? 0) || 0),
    intentional: false,
    closed: false,
    ready: false,
    attempts: new Map(),
    models: [],
    presentCalls: new Map(),
    disposers: [],
    killTimer: null,
    sessionWatchTimer: null,
  };

  let reader = null;

  const write = (event) => {
    if (state.closed) return false;
    try {
      if (!child.stdin || child.stdin.destroyed || !child.stdin.writable) return false;
      child.stdin.write(`${JSON.stringify(event)}\n`);
      return true;
    } catch (error) {
      log(`no se pudo escribir al bridge: ${describeError(error)}`);
      return false;
    }
  };

  /** Limpieza única del handle (no decide si hay respawn). */
  const teardown = (reason) => {
    if (state.closed) return;
    state.closed = true;
    stopSessionWatch();
    for (const dispose of state.disposers.splice(0)) {
      try {
        dispose();
      } catch (error) {
        log(`disposer falló: ${describeError(error)}`);
      }
    }
    if (registry.get(sessionId) === handle) registry.delete(sessionId);
    if (reader) {
      try {
        reader.close();
      } catch {
        /* ya cerrado */
      }
    }
    try {
      child.stdin?.end();
    } catch {
      /* stdin ya cerrado */
    }
    state.killTimer = setTimeout(() => {
      try {
        child.kill();
      } catch (error) {
        log(`kill falló: ${describeError(error)}`);
      }
    }, KILL_GRACE_MS);
    if (typeof state.killTimer?.unref === "function") state.killTimer.unref();
    log(`túnel cerrado (${reason}) sesión=${sessionId}`);
  };

  /** Cierre intencional (comando/off/detach/descarga): no reaparece solo. */
  const close = (reason = "detach") => {
    if (state.closed) return;
    state.intentional = true;
    clearPendingRespawn(sessionId);
    teardown(reason);
  };

  /**
   * Caída inesperada del bridge: cierra este handle y, si el auto-reconnect
   * sigue habilitado para esta sesión, programa el reintento con backoff.
   */
  const handleUnexpectedExit = (reason) => {
    if (state.closed) return;
    teardown(`inesperado: ${reason}`);
    if (!state.auto) return;
    if (disposing) {
      log("auto-reconnect: plugin descargado; no reintento");
      return;
    }
    if (!autoEnabledByEnv()) {
      log("auto-reconnect: desactivado por TGC_TUNNEL_AUTO");
      return;
    }
    if (!autoStateForSession(sessionId)) {
      log("auto-reconnect: sin estado habilitado; no reintento");
      return;
    }
    const attempt = state.respawnAttempt + 1;
    if (attempt > AUTO_MAX_RETRIES) {
      log(`auto-reconnect: agotados ${AUTO_MAX_RETRIES} reintentos (sesión ${sessionId})`);
      return;
    }
    scheduleAutoRespawn({
      agent: state.agent,
      ctx: state.ctx,
      spawnImpl: state.spawnImpl,
      sessionId,
      attempt,
    });
  };

  const handle = { sessionId, title, cwd, close, get child() { return child; } };

  // Watchdog de sesión: si el usuario cierra la sesión (o el harness la
  // descarta) sin cerrar el túnel, se cierra y se olvida el auto-reopen.
  // Se exigen 3 fallos consecutivos para no cerrar por un fallo transitorio.
  let sessionWatchMisses = 0;
  let sessionWatchSeen = false;
  function stopSessionWatch() {
    if (state.sessionWatchTimer === null) return;
    try {
      clearInterval(state.sessionWatchTimer);
    } catch {
      /* timer ya cancelado */
    }
    state.sessionWatchTimer = null;
  }
  function startSessionWatch() {
    const interval = sessionWatchMs();
    if (!interval) return;
    sessionWatchMisses = 0;
    state.sessionWatchTimer = setInterval(() => {
      if (state.closed || disposing) return;
      const exists = sessionExists(ctx, sessionId);
      if (exists === null) return; // sin información fiable: no cerrar
      if (exists) {
        sessionWatchSeen = true;
        sessionWatchMisses = 0;
        return;
      }
      // Si el servicio `agents` nunca listó esta sesión, no cerramos: puede
      // ser una sesión no listable. Solo cerramos tras verla y dejar de verla.
      if (!sessionWatchSeen) return;
      sessionWatchMisses += 1;
      if (sessionWatchMisses < 3) return;
      log(`la sesión ${sessionId} ya no existe; cierro el túnel y olvido el auto-reopen`);
      clearAutoState("sesión cerrada");
      close("session-ended");
    }, interval);
    if (typeof state.sessionWatchTimer?.unref === "function") {
      state.sessionWatchTimer.unref();
    }
  }

  // --- stdout del bridge → acciones sobre el agente ----------------------
  try {
    reader = readline.createInterface({ input: child.stdout, crlfDelay: Infinity });
    reader.on("line", (line) => {
      const raw = String(line ?? "").trim();
      if (!raw) return;
      let message;
      try {
        message = JSON.parse(raw);
      } catch (error) {
        log(`línea no JSON del bridge: ${truncate(raw, 200)}`);
        return;
      }
      handleBridgeMessage(message);
    });
    reader.on("error", (error) => log(`readline: ${describeError(error)}`));
  } catch (error) {
    log(`no se pudo leer stdout del bridge: ${describeError(error)}`);
  }

  const handleBridgeMessage = (message) => {
    const type = typeof message?.type === "string" ? message.type : "";
    try {
      switch (type) {
        case "ready":
          state.ready = true;
          // Bridge sano: la próxima caída vuelve a tener su presupuesto de 3.
          state.respawnAttempt = 0;
          log(`bridge listo tunnel_id=${message.tunnel_id ?? "?"} chat=${message.chat_id ?? "?"}`);
          break;
        case "prompt": {
          const text = typeof message.text === "string" ? message.text : "";
          if (!text.trim()) return;
          log(`prompt del owner id=${message.id ?? "?"}`);
          // `followup` inserta la Message tal cual: necesita identidad y rol
          // (`dsh-llm` createUserMessage) o el request la rechaza.
          Promise.resolve(
            agent.followup?.({
              id: randomUUID(),
              role: "user",
              content: [{ type: "text", text }],
              source: { ...PROMPT_SOURCE },
            }),
          ).catch((error) => log(`followup falló: ${describeError(error)}`));
          break;
        }
        case "cancel": {
          log(`cancel del owner id=${message.id ?? "?"}`);
          Promise.resolve(agent.cancel?.({ kind: "user" })).catch((error) =>
            log(`cancel falló: ${describeError(error)}`),
          );
          break;
        }
        case "detach":
          // Cierre pedido por el owner (Telegram / detach del daemon): no
          // debe reabrirse solo al recargar el plugin.
          log("detach recibido del bridge");
          clearAutoState("detach del owner");
          close("detach");
          break;
        case "command": {
          const commandId = String(message.id ?? "");
          const line = String(message.line ?? "").trim();
          if (!line) return;
          log(`comando del harness: ${truncate(line, 120)}`);
          Promise.resolve(
            Promise.race([
              runHarnessCommand({ ctx, agent, state, line }),
              new Promise((resolve) => {
                const timer = setTimeout(
                  () =>
                    resolve({
                      ok: false,
                      text: "El comando tardó demasiado y se canceló.",
                    }),
                  75000,
                );
                if (typeof timer?.unref === "function") timer.unref();
              }),
            ]),
          )
            .then((result) => {
              write({
                type: "command_result",
                id: commandId,
                ok: Boolean(result?.ok ?? true),
                text: String(result?.text ?? ""),
              });
            })
            .catch((error) => {
              log(`comando del harness falló: ${describeError(error)}`);
              write({
                type: "command_result",
                id: commandId,
                ok: false,
                text: `El comando falló: ${describeError(error)}`,
              });
            });
          break;
        }
        case "media": {
          log(
            `adjuntos del owner: ${(Array.isArray(message.files) ? message.files.length : 0)} archivo(s)`,
          );
          Promise.resolve(ingestMedia({ ctx, agent, message }))
            .then((result) => {
              if (result?.note) write({ type: "note", text: String(result.note) });
            })
            .catch((error) => {
              log(`adjuntos del owner fallaron: ${describeError(error)}`);
              write({
                type: "note",
                text: `⚠️ No pude aplicar el adjunto: ${describeError(error)}`,
              });
            });
          break;
        }
        case "closed":
          // El bridge avisa de su cierre (daemon caído, timeout, EOF...). Si el
          // usuario hubiera pedido detach, el bridge manda antes un "detach"
          // y este handle ya estaría cerrado de forma intencional.
          log(`bridge cerrado: ${truncate(message.reason ?? "")}`);
          handleUnexpectedExit(`bridge: ${truncate(message.reason ?? "closed")}`);
          break;
        default:
          log(`mensaje de bridge desconocido: ${truncate(rawTypeOf(message), 80)}`);
      }
    } catch (error) {
      log(`error aplicando mensaje del bridge: ${describeError(error)}`);
    }
  };
  function rawTypeOf(message) {
    try {
      return JSON.stringify(message);
    } catch {
      return String(message);
    }
  }

  // --- eventos del agente → NDJSON --------------------------------------
  const subscribe = (eventName, listener, global = true) => {
    if (!ctx || typeof ctx.on !== "function") return;
    try {
      let dispose;
      try {
        dispose = ctx.on(eventName, listener, global ? { global: true } : undefined);
      } catch {
        dispose = ctx.on(eventName, listener);
      }
      if (typeof dispose === "function") state.disposers.push(dispose);
    } catch (error) {
      log(`no se pudo suscribir a ${eventName}: ${describeError(error)}`);
    }
  };

  const emitEvent = (event) => write(event);

  const onSessionEvent = (session, event) => {
    try {
      const sid = session?.id ?? session?.header?.id ?? "";
      if (sid && sid !== sessionId) return;
      const data = event?.data ?? {};
      switch (event?.type) {
        case "user/message": {
          const kind = sourceKindOf(data);
          if (kind && kind !== "user") return;
          const text = textOfMessage(data);
          if (!text.trim()) return;
          emitEvent({ type: "user_message", text });
          break;
        }
        case "tool/call": {
          const callId = data?.callId ?? data?.call_id ?? "";
          const toolName = String(data?.name ?? data?.toolName ?? "tool");
          const args = parseJsonMaybe(data?.arguments ?? data?.input);
          if (toolName === "present" && args && Array.isArray(args.files)) {
            const paths = args.files
              .map((entry) => (typeof entry === "string" ? entry : entry?.path))
              .filter((value) => typeof value === "string" && value.trim())
              .map((value) => (path.isAbsolute(value) ? value : path.resolve(state.cwd, value)))
              .slice(0, MAX_MEDIA_OUT_PER_EVENT);
            if (paths.length) state.presentCalls.set(String(callId || toolName), paths);
          }
          emitEvent({
            type: "tool_start",
            id: String(callId || toolName),
            name: toolName,
            summary: summarizeTool(toolName, data?.arguments ?? data?.input),
          });
          break;
        }
        case "tool/result": {
          const callId = data?.message?.source?.callId ?? data?.callId ?? "";
          const isError = Boolean(data?.message?.isError ?? data?.error);
          emitEvent({
            type: "tool_end",
            id: String(callId),
            ok: !isError,
            summary: summarizeToolResult(data),
          });
          const presented = state.presentCalls.get(String(callId));
          if (presented) {
            state.presentCalls.delete(String(callId));
            if (!isError) {
              for (const filePath of presented) {
                try {
                  if (fs.existsSync(filePath)) {
                    emitEvent({
                      type: "media_out",
                      path: filePath,
                      kind: kindFromFilename(filePath),
                    });
                  }
                } catch (error) {
                  log(`no pude revisar ${filePath}: ${describeError(error)}`);
                }
              }
            }
          }
          const blocks = data?.message?.content;
          if (Array.isArray(blocks)) {
            Promise.resolve(mediaOutEvents(ctx, blocks))
              .then((events) => {
                for (const item of events) emitEvent(item);
              })
              .catch((error) =>
                log(`media_out de tool/result falló: ${describeError(error)}`),
              );
          }
          break;
        }
        default:
          break;
      }
    } catch (error) {
      log(`error traduciendo session/event: ${describeError(error)}`);
    }
  };
  subscribe("session/event", onSessionEvent);

  // Estado real del agente (`turn/end` también cae entre turnos encadenados,
  // así que `turn/*` no sirve para busy/idle estable).
  const onAgentStatus = (payload = {}) => {
    try {
      const sid = sessionIdOf(payload.agent);
      if (sid && sid !== sessionId) return;
      const state = payload.status === "running" ? "busy" : payload.status === "idle" ? "idle" : "";
      if (state) emitEvent({ type: "status", state });
    } catch (error) {
      log(`error traduciendo agent/status: ${describeError(error)}`);
    }
  };
  subscribe("agent/status", onAgentStatus);

  const onAssistantStream = ({ agent: frameAgent, frame } = {}) => {
    try {
      const sid = sessionIdOf(frameAgent);
      if (sid && sid !== sessionId) return;
      if (!frame || typeof frame !== "object") return;
      const attemptId = String(frame.attemptId ?? "");
      if (frame.type === "start") {
        state.attempts.set(attemptId, "");
        emitEvent({ type: "assistant_start", id: attemptId });
        return;
      }
      if (frame.type === "chunk") {
        const chunk = frame.chunk ?? {};
        if (chunk.type === "text-delta" && typeof chunk.text === "string" && chunk.text) {
          state.attempts.set(attemptId, (state.attempts.get(attemptId) ?? "") + chunk.text);
          emitEvent({ type: "assistant_delta", id: attemptId, text: chunk.text });
        }
        return;
      }
      if (frame.type === "end") {
        const text = state.attempts.get(attemptId) ?? "";
        state.attempts.delete(attemptId);
        emitEvent({ type: "assistant_end", id: attemptId, text });
      }
    } catch (error) {
      log(`error traduciendo assistant-stream: ${describeError(error)}`);
    }
  };
  subscribe("agent/assistant-stream", onAssistantStream);

  // --- ciclo de vida del proceso hijo -----------------------------------
  const onExit = (code, signal) => {
    if (state.closed) return; // "exit" y "close" pueden llegar los dos
    if (state.killTimer) clearTimeout(state.killTimer);
    log(`bridge terminó code=${code ?? "?"} signal=${signal ?? "?"}`);
    handleUnexpectedExit(`exit code=${code ?? "?"} signal=${signal ?? "?"}`);
  };
  try {
    child.on?.("exit", onExit);
    child.on?.("close", onExit);
    child.on?.("error", (error) => {
      log(`bridge error: ${describeError(error)}`);
      handleUnexpectedExit(`error: ${describeError(error)}`);
    });
    child.stderr?.on?.("data", (chunk) => {
      const text = String(chunk ?? "").trim();
      if (text) log(`stderr: ${truncate(text, 400)}`);
    });
  } catch (error) {
    log(`no se pudo enganchar el ciclo de vida: ${describeError(error)}`);
  }

  // --- hello: primera línea del protocolo -------------------------------
  write({
    type: "hello",
    agent: AGENT,
    session: sessionId,
    title,
    cwd,
    capabilities: { input: true, cancel: true, commands: true, media: true },
  });

  registry.set(sessionId, handle);
  startSessionWatch();
  log(`túnel abierto sesión=${sessionId} título=${title}`);
  return handle;
}

/** Cierra todos los túneles de este plugin (recarga/descarga del agente). */
export function closeAll(reason = "shutdown") {
  clearAllPendingRespawns();
  for (const handle of [...tunnels.values()]) {
    try {
      handle.close(reason);
    } catch (error) {
      log(`closeAll falló: ${describeError(error)}`);
    }
  }
  tunnels.clear();
}

// ---------------------------------------------------------------------------
// Preguntas del agente (ask_user_question) -> Telegram vía `tgc ask`
// ---------------------------------------------------------------------------
/** Tope del daemon (`_ask_global_timeout`): 24 h por pregunta. */
const QUESTION_ASK_TIMEOUT_S = 86400;

/** Error con la forma que el servicio `userQuestions` reconoce. */
function userQuestionError(message, code) {
  const error = new Error(String(message));
  error.name = "UserQuestionError";
  error.code = String(code);
  return error;
}

/** Texto de la pregunta para Telegram (header + detalle incluidos). */
function questionDisplayText(question) {
  const parts = [];
  if (question?.header) parts.push(String(question.header));
  parts.push(String(question?.question ?? "").trim());
  if (question?.detail) parts.push(String(question.detail));
  return truncate(parts.filter((part) => part).join("\n\n"), 3500);
}

/** Argumentos de `tgc ask` para una cadena de preguntas del harness. */
function buildAskArgs(questions) {
  const args = ["ask", "--json", "--total-timeout", String(QUESTION_ASK_TIMEOUT_S)];
  questions.forEach((question, index) => {
    if (index > 0) args.push("--next");
    args.push(questionDisplayText(question));
    args.push("--timeout", String(QUESTION_ASK_TIMEOUT_S));
    for (const [optionIndex, option] of (question.options ?? []).entries()) {
      // value = índice (estable y sin comas); label = texto exacto del harness.
      args.push("--option", `${optionIndex},${String(option?.label ?? "")}`);
    }
    if (question.multiSelect) args.push("--multi");
  });
  return args;
}

/** Traduce la respuesta de `tgc ask` al batch que espera `userQuestions`. */
function answersFromAskPayload(questions, payload) {
  const status = String(payload?.status ?? "");
  if (status !== "answered") {
    const cancelled = status === "cancelled";
    throw userQuestionError(
      cancelled
        ? "ask_user_question cancelled from Telegram"
        : "ask_user_question timed out waiting for Telegram",
      cancelled ? "ASK_CANCELLED" : "ASK_TIMED_OUT",
    );
  }
  const responses = Array.isArray(payload?.responses) ? payload.responses : [];
  return {
    answers: questions.map((question, index) => {
      const response = responses[index] ?? {};
      const labels = (question.options ?? []).map((option) => String(option?.label ?? ""));
      const labelFromValue = (value) => {
        const number = Number(value);
        return Number.isInteger(number) && labels[number] !== undefined
          ? labels[number]
          : String(value ?? "");
      };
      if (question.multiSelect) {
        const values = Array.isArray(response.values) ? response.values : [];
        const item = {
          id: String(question.id),
          selected: values.map(labelFromValue).filter(Boolean),
        };
        if (response.text !== undefined && response.text !== null && String(response.text).trim()) {
          item.custom = String(response.text);
        }
        return item;
      }
      if (response.label !== undefined && response.label !== null && String(response.label).trim()) {
        return { id: String(question.id), selected: [labelFromValue(response.label)] };
      }
      if (response.text !== undefined && response.text !== null && String(response.text).trim()) {
        // Texto libre en single-select: `custom` reemplaza a la opción.
        return { id: String(question.id), selected: [], custom: String(response.text) };
      }
      return { id: String(question.id), selected: [] };
    }),
  };
}

/** Ejecuta `tgc ask --json` y devuelve el batch de respuestas. */
function askViaTgc(request, spawnImpl) {
  return new Promise((resolve, reject) => {
    let child;
    try {
      child = spawnTunnelBridge(spawnImpl, TGC_BIN, buildAskArgs(request.questions));
    } catch (error) {
      reject(userQuestionError(`no pude lanzar tgc ask: ${describeError(error)}`, "NO_PROVIDER"));
      return;
    }
    let stdout = "";
    let stderr = "";
    let done = false;
    const finish = (error, batch) => {
      if (done) return;
      done = true;
      if (error) reject(error);
      else resolve(batch);
    };
    child.stdout?.on?.("data", (chunk) => {
      stdout += String(chunk);
    });
    child.stderr?.on?.("data", (chunk) => {
      stderr += String(chunk);
    });
    child.on?.("error", (error) =>
      finish(userQuestionError(`tgc ask falló: ${describeError(error)}`, "NO_PROVIDER")),
    );
    child.on?.("exit", () => {
      try {
        const payload = JSON.parse(stdout.trim());
        finish(null, answersFromAskPayload(request.questions, payload));
      } catch (error) {
        finish(
          userQuestionError(
            `tgc ask no devolvió una respuesta válida: ${truncate(stderr || stdout, 300) || describeError(error)}`,
            "NO_PROVIDER",
          ),
        );
      }
    });
    // `tgc ask` ya tiene su propio timeout alto; este es solo una red de seguridad.
    const guard = setTimeout(() => {
      try {
        child.kill?.();
      } catch {
        /* ya terminó */
      }
      finish(userQuestionError("tgc ask no terminó", "ASK_TIMED_OUT"));
    }, (QUESTION_ASK_TIMEOUT_S + 300) * 1000);
    if (typeof guard.unref === "function") guard.unref();
  });
}

/**
 * Waterfall `user-questions/request`: si hay un túnel abierto para esa sesión,
 * pregunta por Telegram con timeout de 24 h. Si el harness usa espera *timed*,
 * cuando su ventana expira se sigue esperando la respuesta y se entrega como
 * respuesta tardía (`ctx.userQuestions.answer`).
 */
function questionPipelineHandler(ctx) {
  return (request, next) => {
    const fallback = () => (typeof next === "function" ? next() : undefined);
    try {
      const questions = Array.isArray(request?.questions) ? request.questions : [];
      if (!questions.length) return fallback();
      const sessionId = sessionIdOf(request?.agent);
      let handle = sessionId ? tunnels.get(sessionId) : undefined;
      if (!handle && tunnels.size === 1) handle = [...tunnels.values()][0];
      if (!handle) return fallback();

      const answerPromise = askViaTgc(request, defaultSpawn);
      const callId = request?.wait?.callId;
      const signal = request?.signal;
      if (!callId || !signal || typeof signal.addEventListener !== "function") {
        return answerPromise;
      }
      return new Promise((resolve, reject) => {
        let settled = false;
        const cleanup = () => {
          try {
            signal.removeEventListener?.("abort", onAbort);
          } catch {
            /* signal ya cerrado */
          }
        };
        const onAbort = () => {
          if (settled) return;
          settled = true;
          cleanup();
          // La espera timed expiró: el tool devolverá "pending". Cuando llegue
          // la respuesta de Telegram se entrega como respuesta tardía.
          answerPromise
            .then((batch) => {
              try {
                const service = ctx.userQuestions ?? ctx.get?.("userQuestions");
                if (service && typeof service.answer === "function") {
                  service.answer(request.agent, String(callId), batch);
                  log(`pregunta ${String(callId)} respondida tarde desde Telegram`);
                }
              } catch (error) {
                log(`no pude entregar la respuesta tardía: ${describeError(error)}`);
              }
            })
            .catch((error) => log(`pregunta tardía sin respuesta: ${describeError(error)}`));
          reject(
            userQuestionError(
              "ask_user_question timed out before the user answered",
              "ASK_TIMED_OUT",
            ),
          );
        };
        try {
          signal.addEventListener("abort", onAbort, { once: true });
        } catch {
          /* sin signal: seguir con la respuesta normal */
        }
        answerPromise.then(
          (batch) => {
            if (settled) return;
            settled = true;
            cleanup();
            resolve(batch);
          },
          (error) => {
            if (settled) return;
            settled = true;
            cleanup();
            reject(error);
          },
        );
      });
    } catch (error) {
      log(`pregunta del harness no pipelineada: ${describeError(error)}`);
      return fallback();
    }
  };
}

function commandHandler(ctx) {
  return async (invocation = {}) => {
    try {
      const agent = invocation.agent;
      const rawInput = typeof invocation.rawInput === "string" ? invocation.rawInput.trim() : "";
      const sessionId = sessionIdOf(agent);
      if (!sessionId) {
        return { kind: "error", text: "No pude resolver la sesión actual del agente para abrir el túnel." };
      }
      const existing = tunnels.get(sessionId);
      const wantsClose = /^(off|stop|close|detach|cerrar)$/i.test(rawInput);
      if (existing) {
        // Cualquier cierre manual (off o toggle) desactiva el auto-reconnect:
        // solo se reabre solo si el usuario lo había dejado abierto y se cayó.
        clearAutoState("comando /tgc-tunnel");
        clearPendingRespawn(sessionId);
        existing.close(wantsClose ? "command" : "toggle");
        tunnels.delete(sessionId);
        return { kind: "success", text: `🔌 Túnel cerrado (sesión ${sessionId.slice(0, 8)}).` };
      }
      if (wantsClose) {
        clearAutoState("off sin túnel abierto");
        return { kind: "success", text: "No había ningún túnel abierto para esta sesión." };
      }
      let handle;
      try {
        handle = openTunnel({ agent, ctx });
      } catch (error) {
        log(`no se pudo abrir el túnel: ${describeError(error)}`);
        return {
          kind: "error",
          text: `No se pudo abrir el túnel: ${describeError(error)}. Comprueba que el daemon de tgc esté disponible y que hayas ejecutado \`tgc login\`.`,
        };
      }
      const recorded = recordAutoState({
        agent,
        sessionId,
        cwd: handle.cwd,
        title: handle.title,
      });
      const autoHint = recorded
        ? " Se reabrirá solo si DSH se recarga o el bridge se cae (TGC_TUNNEL_AUTO=0 para desactivarlo)."
        : " Auto-reconnect desactivado (TGC_TUNNEL_AUTO=0).";
      return {
        kind: "success",
        text: `🛰️ Túnel abierto · dsh · sesión ${handle.sessionId.slice(0, 8)}. Escribe en Telegram para hablar con el agente; /tgc-detach para cerrar.${autoHint}`,
      };
    } catch (error) {
      log(`comando /tgc-tunnel falló: ${describeError(error)}`);
      return { kind: "error", text: `El comando del túnel falló: ${describeError(error)}` };
    }
  };
}

/**
 * Monta el plugin: registra `/tgc-tunnel`, programa el auto-open si había un
 * túnel abierto antes de recargar, y limpia todo al descargarse.
 * @param {object} ctx - contexto Cordis.
 */
export function apply(ctx) {
  // (Re)montaje: un plugin nuevo puede reutilizar el módulo tras un dispose.
  disposing = false;
  let disposeQuestions = null;
  const register = () => {
    const description =
      "Espeja esta sesión en Telegram y permite escribir instrucciones desde el móvil (tgc tunnel)";
    const handler = commandHandler(ctx);
    const definition = { name: COMMAND, description, handler };
    let disposeCommand;
    try {
      disposeCommand = ctx.commands.register(definition);
    } catch (error) {
      log(`no se pudo registrar /${COMMAND}: ${describeError(error)}`);
      return () => {};
    }
    const cleanup = () => {
      disposing = true;
      cancelAutoOpenTimer();
      clearAllPendingRespawns();
      try {
        if (typeof disposeCommand === "function") disposeCommand();
      } catch (error) {
        log(`no se pudo desregistrar /${COMMAND}: ${describeError(error)}`);
      }
      try {
        if (typeof disposeQuestions === "function") disposeQuestions();
      } catch (error) {
        log(`no se pudo desregistrar el pipeline de preguntas: ${describeError(error)}`);
      }
      disposeQuestions = null;
      closeAll("plugin-dispose");
    };
    try {
      if (typeof ctx.effect === "function") {
        ctx.effect(() => cleanup, "tgc-tunnel: comando y ciclo de vida");
      } else if (typeof ctx.on === "function") {
        try {
          ctx.on("dispose", cleanup);
        } catch {
          ctx.on("dispose", () => cleanup());
        }
      }
    } catch (error) {
      log(`no se pudo enganchar el efecto de limpieza: ${describeError(error)}`);
    }
    return cleanup;
  };
  register();
  // Preguntas del agente (`ask_user_question`) por Telegram cuando hay túnel.
  if (typeof ctx.on === "function") {
    try {
      const dispose = ctx.on(
        "user-questions/request",
        questionPipelineHandler(ctx),
        { global: true },
      );
      if (typeof dispose === "function") disposeQuestions = dispose;
    } catch (error) {
      log(`no se pudo registrar el pipeline de preguntas: ${describeError(error)}`);
    }
  }
  // Hook de carga/recarga: intenta reabrir el último túnel tras el delay.
  try {
    cancelAutoOpenTimer();
    void attemptAutoOpen({ ctx }).catch((error) =>
      log(`auto-open al cargar falló: ${describeError(error)}`),
    );
  } catch (error) {
    log(`no se pudo programar el auto-open: ${describeError(error)}`);
  }
}

/** Internals exportados para el harness de pruebas (no es API pública). */
export const __internals = Object.freeze({
  openTunnel,
  closeAll,
  sessionIdOf,
  runHarnessCommand,
  ingestMedia,
  mediaOutEvents,
  tunnels,
  bin: TGC_BIN,
  setSpawn: __setSpawnForTests,
  // Auto-reconnect (tests y diagnóstico; no es API pública).
  autoStatePath,
  readAutoState,
  writeAutoState,
  clearAutoState,
  recordAutoState,
  resolveAgentForSession,
  attemptAutoOpen,
  pendingRespawns,
  autoEnabledByEnv,
  autoStateFresh,
  questionPipelineHandler,
  buildAskArgs,
  answersFromAskPayload,
  setAutoBackoffForTests(backoff) {
    if (Array.isArray(backoff) && backoff.length) {
      autoBackoffMs = backoff.map((value) => Math.max(0, Number(value) || 0));
    }
  },
  resetAutoBackoffForTests() {
    autoBackoffMs = [...AUTO_BACKOFF_MS];
  },
});

export default { name, inject, apply };
