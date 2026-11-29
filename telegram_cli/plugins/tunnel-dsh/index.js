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

/** Túneles abiertos por este plugin, indexados por id de sesión. */
const tunnels = new Map();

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
  const candidates = [
    session?.title,
    session?.header?.title,
    agent?.title,
    typeof session?.header?.id === "string" ? `sesión ${session.header.id.slice(0, 8)}` : "",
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

  log(`abriendo bridge: ${Array.isArray(TGC_BIN) ? TGC_BIN.join(" ") : String(TGC_BIN)} ${args.join(" ")}`);
  const child = spawnTunnelBridge(spawnImpl, TGC_BIN, args);
  if (!child || !child.stdin) throw new Error("no se pudo lanzar `tgc tunnel bridge`");

  const state = {
    sessionId,
    title,
    cwd,
    child,
    closed: false,
    ready: false,
    attempts: new Map(),
    models: [],
    presentCalls: new Map(),
    disposers: [],
    killTimer: null,
  };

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

  const close = (reason = "detach") => {
    if (state.closed) return;
    state.closed = true;
    for (const dispose of state.disposers.splice(0)) {
      try {
        dispose();
      } catch (error) {
        log(`disposer falló: ${describeError(error)}`);
      }
    }
    if (registry.get(sessionId) === handle) registry.delete(sessionId);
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

  const handle = { sessionId, title, cwd, close, get child() { return child; } };

  // --- stdout del bridge → acciones sobre el agente ----------------------
  let reader = null;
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
          log("detach recibido del bridge");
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
          log(`bridge cerrado: ${truncate(message.reason ?? "")}`);
          close("closed");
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
    if (state.killTimer) clearTimeout(state.killTimer);
    if (reader) {
      try {
        reader.close();
      } catch {
        /* ya cerrado */
      }
    }
    log(`bridge terminó code=${code ?? "?"} signal=${signal ?? "?"}`);
    close("exit");
  };
  try {
    child.on?.("exit", onExit);
    child.on?.("close", onExit);
    child.on?.("error", (error) => {
      log(`bridge error: ${describeError(error)}`);
      close("error");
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
  log(`túnel abierto sesión=${sessionId} título=${title}`);
  return handle;
}

/** Cierra todos los túneles de este plugin (recarga/descarga del agente). */
export function closeAll(reason = "shutdown") {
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
// Registro Cordis
// ---------------------------------------------------------------------------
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
        existing.close(wantsClose ? "command" : "toggle");
        tunnels.delete(sessionId);
        return { kind: "success", text: `🔌 Túnel cerrado (sesión ${sessionId.slice(0, 8)}).` };
      }
      if (wantsClose) {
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
      return {
        kind: "success",
        text: `🛰️ Túnel abierto · dsh · sesión ${handle.sessionId.slice(0, 8)}. Escribe en Telegram para hablar con el agente; /tgc-detach para cerrar.`,
      };
    } catch (error) {
      log(`comando /tgc-tunnel falló: ${describeError(error)}`);
      return { kind: "error", text: `El comando del túnel falló: ${describeError(error)}` };
    }
  };
}

/**
 * Monta el plugin: registra `/tgc-tunnel` y limpia al descargarse.
 * @param {object} ctx - contexto Cordis.
 */
export function apply(ctx) {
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
      try {
        if (typeof disposeCommand === "function") disposeCommand();
      } catch (error) {
        log(`no se pudo desregistrar /${COMMAND}: ${describeError(error)}`);
      }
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
});

export default { name, inject, apply };
