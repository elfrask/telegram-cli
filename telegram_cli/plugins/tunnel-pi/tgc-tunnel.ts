/**
 * tgc tunnel — extensión de pi coding agent.
 *
 * Registra `/tgc-tunnel` (toggle), espeja la sesión actual en Telegram y aplica
 * los prompts del owner como mensajes de usuario (`pi.sendUserMessage`). Habla
 * NDJSON con `tgc tunnel bridge` por stdio; los fallos se registran en
 * ~/.tgc/logs/tunnel-pi.log y nunca rompen el agente.
 *
 * El instalador (`tgc plug-install tunnel-pi`) sustituye __TGC_BIN__ por el
 * array JSON del ejecutable real. pi carga este archivo con jiti, así que es
 * TypeScript válido con sintaxis JavaScript (sin imports de tipos).
 *
 * @module tgc-tunnel-pi
 */
import { spawn as nodeSpawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import readline from "node:readline";

/** Ejecutable `tgc` resuelto por el instalador (array JSON de argv). */
const TGC_BIN = __TGC_BIN__;

const PLUGIN_ID = "tgc-tunnel";
const AGENT = "pi";
const COMMAND_NAME = "tgc-tunnel";
const LOG_NAME = "tunnel-pi.log";
const MAX_SUMMARY = 160;
const KILL_GRACE_MS = 1500;

/** Túneles abiertos, indexados por id de sesión. */
const tunnels = new Map();
/** Último `ctx` de pi visto (para cancelar / saber si está idle). */
let lastCtx = null;
/** `spawn` efectivo; inyectable desde el harness de pruebas. */
let defaultSpawn = nodeSpawn;

/** Hook interno de pruebas: sustituye `child_process.spawn` (no es API pública). */
export function __setSpawnForTests(fn) {
  defaultSpawn = typeof fn === "function" ? fn : nodeSpawn;
}

// ---------------------------------------------------------------------------
// Utilidades (nunca lanzan hacia pi)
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
  for (const key of ["command", "cmd", "path", "filePath", "pattern", "query", "description", "url"]) {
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

/** Windows: `.cmd`/`.bat` requieren shell; el resto se lanza directo. */
function spawnBridge(spawnImpl, bin, args) {
  const executable = Array.isArray(bin) && bin.length > 0 ? String(bin[0]) : "";
  const prefix = Array.isArray(bin) ? bin.slice(1).map(String) : [];
  const argv = [...prefix, ...args];
  const needsShell = process.platform === "win32" && /\.(cmd|bat)$/i.test(executable);
  const options = {
    stdio: ["pipe", "pipe", "pipe"],
    windowsHide: true,
    env: { ...process.env },
  };
  if (needsShell) return spawnImpl(executable, argv, { ...options, shell: true });
  return spawnImpl(executable, argv, options);
}

function sessionIdOf(ctx) {
  const candidates = [
    ctx?.sessionManager?.getSessionId?.(),
    ctx?.session?.id,
    typeof ctx?.sessionManager?.getSessionFile === "function" ? ctx.sessionManager.getSessionFile() : "",
  ];
  for (const candidate of candidates) {
    if (typeof candidate === "string" && candidate.trim()) return candidate.trim();
  }
  return "";
}

function sessionTitleOf(ctx, pi, sessionID) {
  const candidates = [
    typeof ctx?.sessionManager?.getSessionName === "function" ? ctx.sessionManager.getSessionName() : "",
    typeof pi?.getSessionName === "function" ? pi.getSessionName() : "",
    `pi · ${sessionID.slice(0, 8)}`,
  ];
  for (const candidate of candidates) {
    if (typeof candidate === "string" && candidate.trim()) return truncate(candidate, 120);
  }
  return "pi";
}

// ---------------------------------------------------------------------------
// Túnel
// ---------------------------------------------------------------------------
/**
 * Abre un túnel para una sesión de pi.
 *
 * @param {object} options
 * @param {object} options.pi - API de la extensión.
 * @param {string} options.sessionID
 * @param {string} [options.title]
 * @param {string} [options.cwd]
 * @param {Function} [options.spawnImpl] - inyectable para tests.
 * @returns {object} handle del túnel.
 */
export function createTunnel(options) {
  const pi = options?.pi;
  const sessionID = String(options?.sessionID ?? "");
  if (!sessionID) throw new Error("sessionID vacío");
  if (!Array.isArray(TGC_BIN) || TGC_BIN.length === 0) {
    throw new Error("binario de tgc no configurado (reinstala con tgc plug-install tunnel-pi)");
  }
  const spawnImpl = options?.spawnImpl ?? defaultSpawn;
  const cwd = options?.cwd || process.cwd();
  const title = truncate(options?.title || `pi · ${sessionID.slice(0, 8)}`, 120);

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
    assistant: null,
    assistantSeq: 0,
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

  // --- stdout del bridge → acciones sobre pi -----------------------------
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
          deliverPrompt(pi, text);
          break;
        }
        case "cancel": {
          log(`cancel del owner id=${message.id ?? "?"}`);
          try {
            if (typeof lastCtx?.abort === "function") lastCtx.abort();
            else log("ctx.abort no disponible; cancel ignorado");
          } catch (error) {
            log(`abort falló: ${describeError(error)}`);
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

/** Entrega un prompt de Telegram a pi como mensaje de usuario. */
function deliverPrompt(pi, text) {
  try {
    const idle = typeof lastCtx?.isIdle === "function" ? lastCtx.isIdle() : true;
    const send = pi?.sendUserMessage;
    if (typeof send !== "function") {
      log("pi.sendUserMessage no disponible; prompt descartado");
      return;
    }
    if (idle) {
      Promise.resolve(send(text)).catch((error) => {
        log(`sendUserMessage falló (idle): ${describeError(error)}; reintentando como followUp`);
        retryFollowUp(send, text);
      });
      return;
    }
    retryFollowUp(send, text);
  } catch (error) {
    log(`sendUserMessage lanzó: ${describeError(error)}`);
    retryFollowUp(pi?.sendUserMessage, text);
  }
}

function retryFollowUp(send, text) {
  if (typeof send !== "function") return;
  try {
    Promise.resolve(send(text, { deliverAs: "followUp" })).catch((error) =>
      log(`sendUserMessage(followUp) falló: ${describeError(error)}`),
    );
  } catch (error) {
    log(`sendUserMessage(followUp) lanzó: ${describeError(error)}`);
  }
}

/** Cierra todos los túneles (shutdown/reload de pi). */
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
// Extensión pi
// ---------------------------------------------------------------------------
function subscribe(pi, eventName, handler) {
  try {
    if (typeof pi?.on !== "function") return;
    pi.on(eventName, (event, ctx) => {
      if (ctx) lastCtx = ctx;
      try {
        const result = handler(event, ctx);
        if (result && typeof result.then === "function") {
          result.catch((error) => log(`${eventName} falló: ${describeError(error)}`));
        }
      } catch (error) {
        log(`${eventName} lanzó: ${describeError(error)}`);
      }
    });
  } catch (error) {
    log(`no se pudo suscribir a ${eventName}: ${describeError(error)}`);
  }
}

function writeToTunnels(event, filter) {
  for (const handle of tunnels.values()) {
    try {
      if (filter && !filter(handle)) continue;
      const child = handle.child;
      if (!child?.stdin || child.stdin.destroyed) continue;
      child.stdin.write(`${JSON.stringify(event)}\n`);
    } catch (error) {
      log(`no se pudo escribir evento al bridge: ${describeError(error)}`);
    }
  }
}

export default function tgcTunnelExtension(pi) {
  const toggle = async (args, ctx) => {
    lastCtx = ctx ?? lastCtx;
    const sessionID = sessionIdOf(ctx);
    const notify = (text, kind = "info") => {
      try {
        ctx?.ui?.notify?.(text, kind);
      } catch {
        /* sin UI */
      }
    };
    if (!sessionID) {
      notify("No pude resolver la sesión actual de pi; el túnel no se abrió.", "error");
      log("comando sin sessionID");
      return;
    }
    const existing = tunnels.get(sessionID);
    const wantsClose = /^(off|stop|close|detach|cerrar)$/i.test(String(args ?? "").trim());
    if (existing) {
      existing.close(wantsClose ? "command" : "toggle");
      tunnels.delete(sessionID);
      notify(`🔌 Túnel cerrado (sesión ${sessionID.slice(0, 8)}).`);
      return;
    }
    if (wantsClose) {
      notify("No había ningún túnel abierto para esta sesión.");
      return;
    }
    try {
      createTunnel({
        pi,
        sessionID,
        title: sessionTitleOf(ctx, pi, sessionID),
        cwd: ctx?.cwd || process.cwd(),
      });
      notify(
        `🛰️ Túnel abierto · pi · sesión ${sessionID.slice(0, 8)}. Escribe en Telegram para hablar con el agente; /tgc-detach para cerrar.`,
      );
    } catch (error) {
      log(`no se pudo abrir el túnel: ${describeError(error)}`);
      notify(`No se pudo abrir el túnel: ${describeError(error)}`, "error");
    }
  };

  try {
    pi?.registerCommand?.(COMMAND_NAME, {
      description:
        "Espeja esta sesión en Telegram y permite escribir instrucciones desde el móvil (tgc tunnel)",
      handler: toggle,
    });
  } catch (error) {
    log(`no se pudo registrar /${COMMAND_NAME}: ${describeError(error)}`);
  }

  subscribe(pi, "message_start", (event) => {
    const message = event?.message;
    if (!message) return;
    if (message.role === "user") {
      const text = textFromContent(message.content);
      if (text.trim()) writeToTunnels({ type: "user_message", text }, null);
      return;
    }
    if (message.role === "assistant") {
      for (const handle of tunnels.values()) {
        handle.state.assistant = { id: `a${++handle.state.assistantSeq}`, text: "" };
      }
    }
  });

  subscribe(pi, "message_update", (event) => {
    const message = event?.message;
    if (!message || message.role !== "assistant") return;
    const full = textFromContent(message.content);
    for (const handle of tunnels.values()) {
      const current = handle.state.assistant ?? (handle.state.assistant = { id: `a${++handle.state.assistantSeq}`, text: "" });
      if (full.length > current.text.length) {
        const delta = full.slice(current.text.length);
        current.text = full;
        writeToTunnels({ type: "assistant_delta", id: current.id, text: delta }, (item) => item === handle);
      }
    }
  });

  subscribe(pi, "message_end", (event) => {
    const message = event?.message;
    if (!message || message.role !== "assistant") return;
    const full = textFromContent(message.content);
    for (const handle of tunnels.values()) {
      const current = handle.state.assistant;
      if (!current) continue;
      const text = full || current.text;
      handle.state.assistant = null;
      writeToTunnels({ type: "assistant_end", id: current.id, text }, (item) => item === handle);
    }
  });

  subscribe(pi, "tool_execution_start", (event) => {
    const id = String(event?.toolCallId ?? event?.callId ?? "");
    if (!id) return;
    writeToTunnels({
      type: "tool_start",
      id,
      name: String(event?.toolName ?? event?.name ?? "tool"),
      summary: summarizeTool(event?.args ?? event?.input),
    }, null);
  });

  subscribe(pi, "tool_execution_end", (event) => {
    const id = String(event?.toolCallId ?? event?.callId ?? "");
    if (!id) return;
    const summary = event?.isError
      ? truncate(event?.result?.error ?? event?.result?.message ?? "error")
      : truncate(textFromContent(event?.result?.content) || "");
    writeToTunnels({ type: "tool_end", id, ok: !event?.isError, summary }, null);
  });

  subscribe(pi, "agent_start", () => writeToTunnels({ type: "status", state: "busy" }, null));
  subscribe(pi, "turn_start", () => writeToTunnels({ type: "status", state: "busy" }, null));
  subscribe(pi, "agent_settled", () => writeToTunnels({ type: "status", state: "idle" }, null));
  subscribe(pi, "session_shutdown", () => closeAll("session-shutdown"));
}

export const __internals = Object.freeze({ createTunnel, closeAll, tunnels, setSpawn: __setSpawnForTests });
