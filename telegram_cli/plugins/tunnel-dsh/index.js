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
const PROMPT_SOURCE = Object.freeze({ kind: "user" });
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

/** Windows: un `.cmd`/`.bat` necesita shell; el resto se lanza directo. */
function spawnTunnelBridge(spawnImpl, bin, args) {
  const executable = Array.isArray(bin) && bin.length > 0 ? String(bin[0]) : "";
  const prefix = Array.isArray(bin) ? bin.slice(1).map(String) : [];
  const argv = [...prefix, ...args];
  const needsShell = process.platform === "win32" && /\.(cmd|bat)$/i.test(executable);
  const options = {
    stdio: ["pipe", "pipe", "pipe"],
    windowsHide: true,
    env: { ...process.env },
  };
  if (needsShell) {
    return spawnImpl(executable, argv, { ...options, shell: true });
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
  const args = ["tunnel", "bridge", "--agent", AGENT, "--session", sessionId];
  if (title) args.push("--title", title);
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
          Promise.resolve(
            agent.followup?.({ content: [{ type: "text", text }], source: { ...PROMPT_SOURCE } }),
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
          const toolName = data?.name ?? data?.toolName ?? "tool";
          emitEvent({
            type: "tool_start",
            id: String(callId || toolName),
            name: String(toolName),
            summary: summarizeTool(String(toolName), data?.arguments ?? data?.input),
          });
          break;
        }
        case "tool/result": {
          const callId = data?.message?.source?.callId ?? data?.callId ?? "";
          const isError = Boolean(data?.message?.source?.isError ?? data?.error);
          emitEvent({
            type: "tool_end",
            id: String(callId),
            ok: !isError,
            summary: summarizeToolResult(data),
          });
          break;
        }
        case "turn/start":
          emitEvent({ type: "status", state: "busy" });
          break;
        case "turn/end":
          emitEvent({ type: "status", state: "idle" });
          break;
        default:
          break;
      }
    } catch (error) {
      log(`error traduciendo session/event: ${describeError(error)}`);
    }
  };
  subscribe("session/event", onSessionEvent);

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
    capabilities: { input: true, cancel: true },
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
  return register();
}

/** Internals exportados para el harness de pruebas (no es API pública). */
export const __internals = Object.freeze({
  openTunnel,
  closeAll,
  sessionIdOf,
  tunnels,
  bin: TGC_BIN,
  setSpawn: __setSpawnForTests,
});

export default { name, inject, apply };
