/**
 * tgc tunnel — plugin de opencode (v2, API `setup(ctx)`).
 *
 * Registra `/tgc-tunnel` (toggle), espeja la sesión actual en Telegram y recibe
 * instrucciones del owner. Habla NDJSON con `tgc tunnel bridge` por stdio.
 *
 * El instalador (`tgc plug-install tunnel-opencode`) sustituye __TGC_BIN__ por
 * el array JSON del ejecutable real. Cualquier fallo se registra en
 * ~/.tgc/logs/tunnel-opencode.log y nunca rompe el agente.
 *
 * @module tgc-tunnel-opencode
 */
import { spawn as nodeSpawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import readline from "node:readline";
import * as pluginModule from "@opencode-ai/plugin";

/** `Plugin.define` existe en la API v2; si no, el loader acepta {id, setup}. */
const definePlugin =
  pluginModule?.Plugin?.define ??
  pluginModule?.define ??
  pluginModule?.default?.define ??
  ((relation) => relation);

/** Ejecutable `tgc` resuelto por el instalador (array JSON de argv). */
const TGC_BIN = __TGC_BIN__;

const PLUGIN_ID = "tgc-tunnel";
const AGENT = "opencode";
const COMMAND_NAME = "tgc-tunnel";
const LOG_NAME = "tunnel-opencode.log";
const MAX_SUMMARY = 160;
const KILL_GRACE_MS = 1500;

const EVENT_TYPES = [
  "session.text.started",
  "session.text.delta",
  "session.text.ended",
  "session.tool.called",
  "session.tool.success",
  "session.tool.failed",
  "session.status",
  "session.idle",
];

/** Túneles abiertos, indexados por sessionID. */
const tunnels = new Map();

/** `spawn` efectivo; inyectable desde el harness de pruebas. */
let defaultSpawn = nodeSpawn;

/** Hook interno de pruebas: sustituye `child_process.spawn` (no es API pública). */
export function __setSpawnForTests(fn) {
  defaultSpawn = typeof fn === "function" ? fn : nodeSpawn;
}

// ---------------------------------------------------------------------------
// Utilidades (nunca lanzan hacia opencode)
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
      if (fs.statSync(file).size > 5 * 1024 * 1024) fs.renameSync(file, `${file}.old`);
    } catch {
      /* sin log previo */
    }
    fs.appendFileSync(file, `${new Date().toISOString()} ${text}\n`, "utf8");
  } catch {
    /* jamás romper el agente */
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

async function awaitMaybeEffect(value) {
  // La API v2 puede entregar un Effect (contexto Effect) en vez de Promise;
  // `await` sobre un Effect no lo ejecuta, así que lo resolvemos explícitamente.
  if (
    value &&
    typeof value === "object" &&
    typeof value.pipe === "function" &&
    typeof value.then !== "function"
  ) {
    const { Effect } = await import("effect");
    return await Effect.runPromise(value);
  }
  return await value;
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

function summarizeTool(args) {
  if (typeof args === "string" && args.trim()) return truncate(args);
  if (!args || typeof args !== "object") return "";
  for (const key of [
    "command",
    "cmd",
    "filePath",
    "file_path",
    "path",
    "pattern",
    "query",
    "description",
    "url",
  ]) {
    const value = args[key];
    if (typeof value === "string" && value.trim()) return truncate(value);
  }
  return shortJson(args);
}

function textFromContent(content) {
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) return "";
  return content
    .filter((block) => block && typeof block.text === "string")
    .map((block) => block.text)
    .join("");
}

/** Windows: `.cmd`/`.bat` necesitan `cmd.exe`; el resto se lanza directo. */
function spawnBridge(spawnImpl, bin, args) {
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
    // `shell:true` concatena los args y rompe --title/--cwd con espacios;
    // pasar por cmd.exe /d /c deja que Node cite cada argumento.
    const comspec = process.env.ComSpec || "cmd.exe";
    return spawnImpl(comspec, ["/d", "/c", executable, ...argv], options);
  }
  return spawnImpl(executable, argv, options);
}

// ---------------------------------------------------------------------------
// Túnel
// ---------------------------------------------------------------------------
/**
 * Abre un túnel para una sesión de opencode.
 *
 * @param {object} options
 * @param {object} options.ctx - contexto del plugin (event/session).
 * @param {string} options.sessionID - sesión a espejar.
 * @param {string} [options.title]
 * @param {string} [options.cwd]
 * @param {Function} [options.spawnImpl] - inyectable para tests.
 * @returns {object} handle del túnel.
 */
export function createTunnel(options) {
  const ctx = options?.ctx;
  const sessionID = String(options?.sessionID ?? "");
  if (!sessionID) throw new Error("sessionID vacío");
  if (!Array.isArray(TGC_BIN) || TGC_BIN.length === 0) {
    throw new Error("binario de tgc no configurado (reinstala con tgc plug-install tunnel-opencode)");
  }
  const spawnImpl = options?.spawnImpl ?? defaultSpawn;
  const cwd = options?.cwd || process.cwd();
  const title = truncate(options?.title || `opencode · ${sessionID.slice(0, 8)}`, 120);

  const args = ["tunnel", "bridge", "--agent", AGENT, "--session", sessionID];
  if (title) args.push("--title", title);
  if (cwd) args.push("--cwd", cwd);
  log(`abriendo bridge sesión=${sessionID}`);

  const child = spawnBridge(spawnImpl, TGC_BIN, args);
  if (!child || !child.stdin) throw new Error("no se pudo lanzar `tgc tunnel bridge`");

  const state = {
    sessionID,
    child,
    closed: false,
    ready: false,
    assistantText: new Map(),
    knownUserMessages: new Set(),
    emittedUserParts: new Set(),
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
    if (tunnels.get(sessionID) === handle) tunnels.delete(sessionID);
    try {
      child.stdin?.end();
    } catch {
      /* ya cerrado */
    }
    const timer = setTimeout(() => {
      try {
        child.kill();
      } catch (error) {
        log(`kill falló: ${describeError(error)}`);
      }
    }, KILL_GRACE_MS);
    if (typeof timer?.unref === "function") timer.unref();
    log(`túnel cerrado (${reason}) sesión=${sessionID}`);
  };

  const handle = { sessionID, title, close, state, get child() { return child; } };

  // --- stdout del bridge → acciones sobre opencode -----------------------
  let reader = null;
  try {
    reader = readline.createInterface({ input: child.stdout, crlfDelay: Infinity });
    reader.on("line", (line) => {
      const raw = String(line ?? "").trim();
      if (!raw) return;
      let message;
      try {
        message = JSON.parse(raw);
      } catch {
        log(`línea no JSON del bridge: ${truncate(raw, 200)}`);
        return;
      }
      applyBridgeMessage(message);
    });
    reader.on("error", (error) => log(`readline: ${describeError(error)}`));
  } catch (error) {
    log(`no se pudo leer stdout: ${describeError(error)}`);
  }

  const applyBridgeMessage = (message) => {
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
          const send = ctx?.session?.prompt;
          if (typeof send !== "function") {
            log("ctx.session.prompt no disponible: prompt descartado");
            return;
          }
          Promise.resolve(awaitMaybeEffect(send({ sessionID, text, delivery: "queue" }))).catch((error) =>
            log(`session.prompt falló: ${describeError(error)}`),
          );
          break;
        }
        case "cancel": {
          log(`cancel del owner id=${message.id ?? "?"}`);
          const interrupt = ctx?.session?.interrupt;
          const abort = ctx?.session?.abort;
          try {
            if (typeof interrupt === "function") {
              Promise.resolve(awaitMaybeEffect(interrupt({ sessionID }))).catch((error) =>
                log(`session.interrupt falló: ${describeError(error)}`),
              );
            } else if (typeof abort === "function") {
              Promise.resolve(awaitMaybeEffect(abort({ sessionID }))).catch((error) =>
                log(`session.abort falló: ${describeError(error)}`),
              );
            } else {
              log("no hay API de cancelación disponible; cancel ignorado");
            }
          } catch (error) {
            log(`cancel falló: ${describeError(error)}`);
          }
          break;
        }
        case "detach":
          close("detach");
          break;
        case "closed":
          log(`bridge cerrado: ${truncate(message.reason ?? "")}`);
          close("closed");
          break;
        default:
          log(`mensaje de bridge desconocido: ${truncate(JSON.stringify(message), 80)}`);
      }
    } catch (error) {
      log(`error aplicando mensaje del bridge: ${describeError(error)}`);
    }
  };

  // --- ciclo de vida ----------------------------------------------------
  try {
    const onExit = (code, signal) => {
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

  write({
    type: "hello",
    agent: AGENT,
    session: sessionID,
    title,
    cwd,
    capabilities: { input: true, cancel: true },
  });

  tunnels.set(sessionID, handle);
  log(`túnel abierto sesión=${sessionID}`);
  return handle;
}

function sessionIdOfEvent(event) {
  const properties = event?.properties ?? event?.data ?? {};
  return typeof properties.sessionID === "string" ? properties.sessionID : "";
}

/** Traduce un evento del SDK de opencode a NDJSON del bridge. */
export function forwardEvent(event) {
  if (!event || typeof event !== "object") return;
  const sessionID = sessionIdOfEvent(event);
  if (!sessionID) return;
  const tunnel = tunnels.get(sessionID);
  if (!tunnel) return;
  const child = tunnel.child;
  if (!child?.stdin || child.stdin.destroyed) return;
  const emit = (payload) => {
    try {
      child.stdin.write(`${JSON.stringify(payload)}\n`);
    } catch (error) {
      log(`no se pudo escribir al bridge: ${describeError(error)}`);
    }
  };
  forwardTo(event, emit);
}

function forwardTo(event, emit) {
  const type = event.type;
  const properties = event?.properties ?? event?.data ?? {};
  switch (type) {
    case "session.prompt.admitted": {
      const prompt = properties.prompt ?? {};
      const text = typeof prompt.text === "string" ? prompt.text : "";
      if (typeof properties.messageID === "string") {
        tunnelMessageSeen(properties.sessionID, properties.messageID);
      }
      if (text.trim()) emit({ type: "user_message", text });
      break;
    }
    case "message.updated": {
      const info = properties.info ?? {};
      if (info.role === "user" && typeof info.id === "string") {
        tunnelMessageSeen(properties.sessionID, info.id);
      }
      if (info.role === "assistant" && typeof info.error?.name === "string") {
        emit({ type: "error", message: truncate(info.error?.data?.message ?? info.error.name) });
      }
      break;
    }
    case "message.part.updated": {
      const part = properties.part ?? {};
      if (part.type !== "text" || typeof part.text !== "string") break;
      const sessionID = properties.sessionID;
      if (sessionID === undefined) break;
      const known = tunnels.get(sessionID);
      if (!known) break;
      const userMessages = stateOf(known)?.knownUserMessages;
      if (!userMessages || !userMessages.has(part.messageID)) break;
      const key = `${part.messageID}:${part.id ?? ""}`;
      const emitted = stateOf(known)?.emittedUserParts;
      if (emitted?.has(key)) break;
      emitted?.add(key);
      if (part.text.trim()) emit({ type: "user_message", text: part.text });
      break;
    }
    case "session.text.started": {
      const id = String(properties.textID ?? "");
      const state = tunnels.get(properties.sessionID);
      stateOf(state)?.assistantText.set(id, "");
      emit({ type: "assistant_start", id });
      break;
    }
    case "session.text.delta": {
      const id = String(properties.textID ?? "");
      const state = stateOf(tunnels.get(properties.sessionID));
      const delta = typeof properties.delta === "string" ? properties.delta : "";
      if (state && id) state.assistantText.set(id, (state.assistantText.get(id) ?? "") + delta);
      if (delta) emit({ type: "assistant_delta", id, text: delta });
      break;
    }
    case "session.text.ended": {
      const id = String(properties.textID ?? "");
      const state = stateOf(tunnels.get(properties.sessionID));
      const text = typeof properties.text === "string" ? properties.text : (state?.assistantText.get(id) ?? "");
      state?.assistantText.delete(id);
      emit({ type: "assistant_end", id, text });
      break;
    }
    case "session.tool.called": {
      emit({
        type: "tool_start",
        id: String(properties.callID ?? ""),
        name: String(properties.tool ?? "tool"),
        summary: summarizeTool(properties.input),
      });
      break;
    }
    case "session.tool.success": {
      emit({
        type: "tool_end",
        id: String(properties.callID ?? ""),
        ok: true,
        summary: truncate(textFromContent(properties.content)),
      });
      break;
    }
    case "session.tool.failed": {
      const error = properties.error ?? {};
      emit({
        type: "tool_end",
        id: String(properties.callID ?? ""),
        ok: false,
        summary: truncate(error.message ?? error.name ?? "error"),
      });
      break;
    }
    case "session.status": {
      const kind = properties.status?.type;
      if (kind === "idle") emit({ type: "status", state: "idle" });
      else if (kind) emit({ type: "status", state: "busy" });
      break;
    }
    case "session.idle":
      emit({ type: "status", state: "idle" });
      break;
    case "session.error": {
      const message = properties.error?.data?.message ?? properties.error?.name ?? "error de sesión";
      emit({ type: "error", message: truncate(message) });
      break;
    }
    default:
      break;
  }
}

function stateOf(handle) {
  return handle?.state;
}

function tunnelMessageSeen(sessionID, messageID) {
  const handle = tunnels.get(sessionID);
  stateOf(handle)?.knownUserMessages.add(messageID);
}

/** Cierra todos los túneles (dispose/reload del plugin). */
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
// Plugin v2 (setup)
// ---------------------------------------------------------------------------
async function setup(ctx) {
  const abort = new AbortController();
  let registration = null;
  let streamTask = null;

  const startTunnelFor = async (sessionID) => {
    if (!sessionID) return { ok: false, text: "No pude resolver la sesión actual." };
    const existing = tunnels.get(sessionID);
    if (existing) {
      existing.close("toggle");
      tunnels.delete(sessionID);
      return { ok: true, closed: true };
    }
    let title = `opencode · ${sessionID.slice(0, 8)}`;
    let cwd = process.cwd();
    try {
      const info = await awaitMaybeEffect(ctx.session?.get?.({ sessionID }));
      const session = info?.data ?? info;
      if (typeof session?.title === "string" && session.title.trim()) title = session.title;
      if (typeof session?.directory === "string" && session.directory.trim()) cwd = session.directory;
      else if (typeof session?.path?.cwd === "string") cwd = session.path.cwd;
    } catch (error) {
      log(`no se pudo leer la sesión: ${describeError(error)}`);
    }
    const handle = createTunnel({ ctx, sessionID, title, cwd });
    return { ok: true, closed: false, sessionID, handle };
  };

  try {
    registration = await ctx.command.transform((draft) => {
      draft.add({
        name: COMMAND_NAME,
        description:
          "Espeja esta sesión en Telegram y permite escribir instrucciones desde el móvil (tgc tunnel)",
        execute: async (input) => {
          try {
            const sessionID = String(input?.sessionID ?? input?.session?.id ?? "");
            const result = await startTunnelFor(sessionID);
            if (!result.ok) {
              log(result.text);
              return;
            }
            log(
              result.closed
                ? `túnel cerrado por comando sesión=${sessionID}`
                : `túnel abierto por comando sesión=${sessionID}`,
            );
          } catch (error) {
            log(`comando /${COMMAND_NAME} falló: ${describeError(error)}`);
          }
        },
      });
    });
  } catch (error) {
    log(`no se pudo registrar /${COMMAND_NAME}: ${describeError(error)}`);
  }

  try {
    const stream = ctx.event?.subscribe?.({ types: EVENT_TYPES }, { signal: abort.signal });
    if (stream) {
      streamTask = (async () => {
        try {
          for await (const event of stream) {
            forwardEvent(event);
          }
        } catch (error) {
          if (!abort.signal.aborted) log(`suscripción de eventos terminó: ${describeError(error)}`);
        }
      })();
    } else {
      log("ctx.event.subscribe no disponible: el túnel no espejará eventos");
    }
  } catch (error) {
    log(`no se pudo suscribir a eventos: ${describeError(error)}`);
  }

  return async () => {
    try {
      abort.abort();
    } catch {
      /* ya abortado */
    }
    try {
      await streamTask;
    } catch {
      /* terminado */
    }
    try {
      await registration?.dispose?.();
    } catch (error) {
      log(`dispose de comando falló: ${describeError(error)}`);
    }
    closeAll("plugin-dispose");
  };
}

export const __internals = Object.freeze({ createTunnel, closeAll, forwardEvent, tunnels, setSpawn: __setSpawnForTests });

export default definePlugin({ id: PLUGIN_ID, setup });
