"""CSS y JavaScript embebidos en las paginas de la mini app.

Se mantienen en un modulo Python para que el runtime congelado (PyInstaller)
no dependa de archivos de datos externos y para respetar la regla de cero
efectos colaterales al importar.
"""

PAGE_CSS = r"""
:root {
  --bg: #f5f3ef;
  --surface: #fffdf9;
  --surface-2: #efede8;
  --ink: #1d2422;
  --muted: #5f6966;
  --line: #d9dedb;
  --line-strong: #b8c1bd;
  --accent: #0f766e;
  --accent-ink: #f0fdfa;
  --danger: #b42318;
  --danger-soft: #fef3f2;
  --success: #166534;
  --success-soft: #f0fdf4;
  --shadow: 0 1px 2px rgba(29, 36, 34, .05), 0 12px 32px rgba(29, 36, 34, .07);
  --radius-sm: 8px;
  --radius-md: 12px;
  --radius-xl: 20px;
  --font: system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace;
  color-scheme: light dark;
}

@media (prefers-color-scheme: dark) {
  :root:not(.theme-light) {
    --bg: #121716;
    --surface: #1a211f;
    --surface-2: #222b29;
    --ink: #eef2f0;
    --muted: #a3afab;
    --line: #303a37;
    --line-strong: #46534f;
    --accent: #5eaaa0;
    --accent-ink: #081816;
    --danger: #fca5a5;
    --danger-soft: #351a18;
    --success: #86efac;
    --success-soft: #142b1d;
    --shadow: 0 1px 2px rgba(0, 0, 0, .25), 0 16px 40px rgba(0, 0, 0, .28);
  }
}

html.theme-dark {
  --bg: #121716;
  --surface: #1a211f;
  --surface-2: #222b29;
  --ink: #eef2f0;
  --muted: #a3afab;
  --line: #303a37;
  --line-strong: #46534f;
  --accent: #5eaaa0;
  --accent-ink: #081816;
  --danger: #fca5a5;
  --danger-soft: #351a18;
  --success: #86efac;
  --success-soft: #142b1d;
  --shadow: 0 1px 2px rgba(0, 0, 0, .25), 0 16px 40px rgba(0, 0, 0, .28);
  color-scheme: dark;
}

html.theme-light {
  color-scheme: light;
}

*, *::before, *::after { box-sizing: border-box; }
[hidden] { display: none !important; }

html { -webkit-text-size-adjust: 100%; scroll-behavior: smooth; }

body {
  margin: 0;
  min-height: 100vh;
  background: var(--bg);
  color: var(--ink);
  font-family: var(--font);
  font-size: 16px;
  line-height: 1.55;
  -webkit-font-smoothing: antialiased;
}

body::before {
  content: "";
  position: fixed;
  inset: 0;
  z-index: -1;
  background:
    radial-gradient(1100px 520px at 12% -8%, color-mix(in srgb, var(--accent) 13%, transparent), transparent 62%),
    linear-gradient(180deg, color-mix(in srgb, var(--surface) 55%, transparent), transparent 420px);
  pointer-events: none;
}

a { color: var(--accent); text-underline-offset: 3px; }
a:hover { text-decoration-thickness: 2px; }
code { font-family: var(--mono); font-size: .92em; }

.skip-link {
  position: absolute;
  left: 16px;
  top: -80px;
  z-index: 20;
  padding: 10px 14px;
  background: var(--ink);
  color: var(--surface);
  border-radius: var(--radius-sm);
  text-decoration: none;
}
.skip-link:focus { top: 12px; }

.shell {
  width: min(100% - 28px, 720px);
  margin: 0 auto;
  padding: 40px 0 32px;
}

.form-card {
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius-xl);
  box-shadow: var(--shadow);
  padding: clamp(22px, 4vw, 44px);
  overflow-wrap: anywhere;
}

.form-kicker {
  margin: 0 0 8px;
  color: var(--muted);
  font-size: 12px;
  font-weight: 650;
  letter-spacing: .12em;
  line-height: 1.2;
  text-transform: uppercase;
}

.form-header > h1,
.closed-card > h1,
.home-card > h1 {
  margin: 0 0 18px;
  font-size: clamp(30px, 7vw, 44px);
  line-height: 1.04;
  letter-spacing: -.035em;
  text-wrap: balance;
}

.form-uses {
  margin: 16px 0 0;
  color: var(--muted);
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}

.description { margin-top: 0; }
.description > :first-child { margin-top: 0; }
.description > :last-child { margin-bottom: 0; }

.markdown h2, .markdown h3, .markdown h4 { margin: 22px 0 8px; line-height: 1.2; letter-spacing: -.015em; }
.markdown h2 { font-size: 21px; }
.markdown h3 { font-size: 18px; }
.markdown h4 { font-size: 16px; }
.markdown p { margin: 0 0 10px; }
.markdown ul, .markdown ol { margin: 0 0 12px; padding-left: 22px; }
.markdown li { margin: 4px 0; }
.markdown blockquote {
  margin: 14px 0;
  padding: 2px 0 2px 16px;
  border-left: 3px solid var(--accent);
  color: var(--muted);
}
.markdown pre {
  margin: 12px 0;
  padding: 14px;
  overflow-x: auto;
  background: var(--surface-2);
  border-radius: var(--radius-sm);
  font-size: 13px;
}
.markdown code { padding: .1em .3em; background: var(--surface-2); border-radius: 4px; }
.markdown pre code { padding: 0; background: transparent; }

.block-text { margin: 14px 0 0; color: var(--muted); }

.legend {
  margin: 16px 0;
  padding: 14px 16px;
  background: color-mix(in srgb, var(--accent) 8%, var(--surface));
  border: 1px solid color-mix(in srgb, var(--accent) 24%, var(--line));
  border-radius: var(--radius-md);
  font-size: 14px;
}

.media { margin: 18px 0; }
.media img, .media video { display: block; width: 100%; height: auto; border-radius: var(--radius-md); border: 1px solid var(--line); }
.media audio { width: 100%; }
.media figcaption { margin-top: 8px; color: var(--muted); font-size: 13px; }

.divider { margin: 24px 0; border: 0; border-top: 1px solid var(--line); }

.form-card h2, .form-card h3, .form-card h4 { letter-spacing: -.015em; line-height: 1.2; }
.form-card > .block-text:first-child { margin-top: 0; }

.page-footer {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  justify-content: center;
  margin-top: 18px;
  color: var(--muted);
  font-size: 12px;
  text-align: center;
}

.form-status { margin-top: 18px; }
.form-status:empty { display: none; }
.form-status.is-error, .form-error { color: var(--danger); }
.form-success { color: var(--success); }
.form-error, .form-success { margin: 12px 0; font-size: 14px; }

.verify-form { display: grid; gap: 12px; max-width: 340px; margin-top: 20px; }
.code-input {
  width: 100%;
  min-height: 56px;
  padding: 10px 14px;
  font-family: var(--mono);
  font-size: 28px;
  letter-spacing: .3em;
  text-align: center;
}

.home-url {
  margin: 12px 0;
  padding: 12px 14px;
  background: var(--surface-2);
  border-radius: var(--radius-sm);
  font-family: var(--mono);
  font-size: 13px;
  word-break: break-all;
}

.form-builder { margin-top: 26px; }

.field { margin: 0 0 20px; padding: 0; border: 0; }
fieldset.field { min-width: 0; }

.field-label {
  display: block;
  margin: 0 0 6px;
  padding: 0;
  font-weight: 650;
  font-size: 15px;
  line-height: 1.35;
}
.optional {
  margin-left: 6px;
  color: var(--muted);
  font-weight: 450;
  font-size: 12px;
}
.field-help {
  margin: 0 0 8px;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.45;
}
.field-error {
  display: block;
  margin: 6px 0 0;
  color: var(--danger);
  font-size: 13px;
  font-weight: 550;
}
.field-error[hidden] { display: none; }

.input, .select, .textarea, .file-input {
  width: 100%;
  min-height: 46px;
  padding: 11px 12px;
  border: 1px solid var(--line-strong);
  border-radius: var(--radius-sm);
  background: var(--surface);
  color: var(--ink);
  font: inherit;
  font-size: 16px;
  line-height: 1.4;
  transition: border-color 120ms ease, box-shadow 120ms ease;
}
.textarea { min-height: 110px; resize: vertical; }
.select { appearance: auto; }
.input::placeholder, .textarea::placeholder { color: color-mix(in srgb, var(--muted) 72%, transparent); }
.input:hover, .select:hover, .textarea:hover, .file-input:hover { border-color: var(--accent); }
.input:focus-visible, .select:focus-visible, .textarea:focus-visible, .file-input:focus-visible,
.btn:focus-visible, .choice input:focus-visible, .file-remove:focus-visible, .sig-clear:focus-visible {
  outline: 3px solid color-mix(in srgb, var(--accent) 45%, transparent);
  outline-offset: 2px;
  border-color: var(--accent);
}
.field-invalid .input, .field-invalid .select, .field-invalid .textarea, .field-invalid .file-drop,
.field-invalid .choice-list, .field-invalid .signature-canvas, .field-invalid .fieldset {
  border-color: var(--danger);
}

.field-row { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
.choice-list { display: grid; gap: 8px; }
.choice {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  min-height: 44px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: var(--surface);
  cursor: pointer;
}
.choice:hover { border-color: var(--line-strong); }
.choice input { margin: 3px 0 0; accent-color: var(--accent); width: 18px; height: 18px; flex: none; }
.choice span { display: block; }

.checkbox-row {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  min-height: 44px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: var(--surface);
  cursor: pointer;
}
.checkbox-row input { margin-top: 3px; accent-color: var(--accent); width: 18px; height: 18px; flex: none; }

.rating-list { display: flex; flex-wrap: wrap; gap: 8px; }
.rating-choice {
  min-width: 44px;
  min-height: 44px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 1px solid var(--line-strong);
  border-radius: var(--radius-sm);
  background: var(--surface);
  cursor: pointer;
  font-variant-numeric: tabular-nums;
  font-weight: 650;
}
.rating-choice input { position: absolute; opacity: 0; width: 1px; height: 1px; }
.rating-choice:has(input:checked) { background: var(--accent); border-color: var(--accent); color: var(--accent-ink); }
.rating-choice:has(input:focus-visible) { outline: 3px solid color-mix(in srgb, var(--accent) 45%, transparent); outline-offset: 2px; }

.range-row { display: flex; align-items: center; gap: 12px; }
.range-row input { flex: 1; accent-color: var(--accent); min-height: 44px; }
.range-output { min-width: 44px; text-align: right; font-variant-numeric: tabular-nums; font-weight: 650; }

.char-count { display: block; margin-top: 5px; color: var(--muted); font-size: 12px; font-variant-numeric: tabular-nums; text-align: right; }

.file-drop {
  position: relative;
  border: 1px dashed var(--line-strong);
  border-radius: var(--radius-md);
  background: color-mix(in srgb, var(--surface-2) 65%, transparent);
  padding: 12px;
  transition: border-color 120ms ease, background 120ms ease;
}
.file-drop.is-dragover { border-color: var(--accent); background: color-mix(in srgb, var(--accent) 9%, var(--surface)); }
.file-input { border: 0; padding: 4px 0; background: transparent; min-height: 44px; }
.file-input::file-selector-button {
  margin-right: 10px;
  padding: 8px 12px;
  border: 1px solid var(--line-strong);
  border-radius: 7px;
  background: var(--surface);
  color: var(--ink);
  font: inherit;
  font-size: 14px;
  cursor: pointer;
}
.file-hint { margin: 0 0 4px; color: var(--muted); font-size: 12px; }
.file-list { display: grid; gap: 8px; margin-top: 8px; }
.file-chip {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 44px;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: var(--surface);
}
.file-thumb { width: 44px; height: 44px; object-fit: cover; border-radius: 6px; flex: none; background: var(--surface-2); }
.file-meta { min-width: 0; flex: 1; }
.file-name { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 13px; font-weight: 600; }
.file-size { display: block; color: var(--muted); font-size: 12px; font-variant-numeric: tabular-nums; }
.file-remove {
  border: 1px solid var(--line);
  border-radius: 7px;
  background: transparent;
  color: var(--ink);
  min-width: 44px;
  min-height: 44px;
  cursor: pointer;
  font: inherit;
  font-size: 13px;
}
.file-remove:hover { border-color: var(--danger); color: var(--danger); }

.media-actions { display: flex; flex-wrap: wrap; gap: 8px; margin: 0 0 10px; }
.camera-preview[hidden] { display: none; }
.camera-preview {
  margin: 0 0 10px;
  padding: 10px;
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  background: var(--surface-2);
}
.camera-video { display: block; width: 100%; max-height: 360px; background: #000; border-radius: var(--radius-sm); margin-bottom: 10px; }
.media-note { margin: 8px 0 0; color: var(--muted); font-size: 12px; }
.recording { color: var(--danger); font-weight: 650; font-variant-numeric: tabular-nums; }

.btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  min-height: 46px;
  padding: 10px 16px;
  border: 1px solid transparent;
  border-radius: 10px;
  background: var(--surface);
  color: var(--ink);
  font: inherit;
  font-size: 15px;
  font-weight: 650;
  line-height: 1.2;
  cursor: pointer;
  text-decoration: none;
  transition: transform 120ms ease, background 120ms ease, border-color 120ms ease;
}
.btn:hover { border-color: var(--line-strong); }
.btn:active { transform: translateY(1px); }
.btn[disabled] { opacity: .6; cursor: not-allowed; transform: none; }
.btn-primary { background: var(--accent); border-color: var(--accent); color: var(--accent-ink); }
.btn-primary:hover { background: color-mix(in srgb, var(--accent) 86%, black); border-color: transparent; }
.btn-secondary { border-color: var(--line-strong); }
.btn-small { min-height: 40px; padding: 8px 12px; font-size: 13px; }

.form-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; margin-top: 24px; }
.draft-note { margin-left: auto; color: var(--muted); font-size: 12px; font-variant-numeric: tabular-nums; }
.connection-note {
  margin: 14px 0 0;
  padding: 10px 12px;
  border: 1px solid color-mix(in srgb, var(--danger) 35%, var(--line));
  border-radius: var(--radius-sm);
  background: var(--danger-soft);
  color: var(--danger);
  font-size: 13px;
}
.connection-note[hidden] { display: none; }

.success-card { text-align: left; }
.success-mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 42px;
  height: 42px;
  margin-bottom: 14px;
  border-radius: 50%;
  background: var(--success-soft);
  color: var(--success);
  font-size: 22px;
  font-weight: 700;
}
.success-card h2 { margin: 0 0 8px; font-size: 26px; letter-spacing: -.03em; }
.success-card p { margin: 0 0 14px; color: var(--muted); }
.notice {
  margin: 0 0 18px;
  padding: 11px 13px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: var(--surface-2);
  color: var(--muted);
  font-size: 13px;
}
.summary-errors {
  margin: 0 0 20px;
  padding: 14px 16px;
  border: 1px solid color-mix(in srgb, var(--danger) 35%, var(--line));
  border-radius: var(--radius-md);
  background: var(--danger-soft);
  color: var(--danger);
  font-size: 14px;
}
.summary-errors ul { margin: 8px 0 0; padding-left: 18px; }
.summary-errors a { color: inherit; font-weight: 600; }
.noscript { margin-top: 14px; padding: 12px; border: 1px solid var(--line); border-radius: var(--radius-sm); background: var(--surface-2); }
.signature-wrap { border: 1px solid var(--line-strong); border-radius: var(--radius-sm); overflow: hidden; background: #fff; touch-action: none; }
.signature-canvas { display: block; width: 100%; height: 180px; cursor: crosshair; touch-action: none; background: #fff; }
.signature-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; }
.sig-clear { min-height: 40px; }

@media (max-width: 520px) {
  .shell { width: min(100% - 18px, 720px); padding-top: 18px; }
  .form-card { border-radius: 16px; }
  .field-row { grid-template-columns: 1fr; }
  .draft-note { margin-left: 0; width: 100%; }
}

@media (prefers-reduced-motion: reduce) {
  html { scroll-behavior: auto; }
  *, *::before, *::after { transition: none !important; animation: none !important; }
}
"""


FORM_JS = r"""
(function () {
  "use strict";

  var bootNode = document.getElementById("form-bootstrap");
  if (!bootNode) return;
  var boot;
  try { boot = JSON.parse(bootNode.textContent || "{}"); } catch (_error) { return; }
  var formDef = boot.form || {};
  var fields = Array.isArray(formDef.fields) ? formDef.fields : [];
  var endpoints = boot.endpoints || {};
  var root = document.getElementById("form-root");
  if (!root) return;

  var formId = String(boot.form_id || formDef.id || "");
  var currentState = boot.state || {};
  var controllers = [];
  var serverErrors = {};
  var submitting = false;
  var dirty = false;
  var saveTimer = 0;
  var submitTimer = null;
  var pollTimer = null;
  var memoryStore = {};
  var clientId = null;
  var autosave = !(formDef.reconnect && formDef.reconnect.autosave === false);
  var pollMs = (formDef.reconnect && Number(formDef.reconnect.poll_ms)) || 6000;
  var draftKey = "tgc-form:" + formId + ":draft:" + String((boot.manifest && boot.manifest.updated_at) || "0");
  var clientKey = "tgc-form:" + formId + ":client";
  var receiptKey = "tgc-form:" + formId + ":receipt";
  var pendingKey = "tgc-form:" + formId + ":pending";

  var connectionNote = document.createElement("p");
  connectionNote.className = "connection-note";
  connectionNote.hidden = true;
  connectionNote.setAttribute("role", "status");
  connectionNote.setAttribute("aria-live", "polite");
  root.parentNode.insertBefore(connectionNote, root);

  function storeGet(key) {
    try {
      var value = window.localStorage.getItem(key);
      if (value !== null) return value;
    } catch (_error) { /* almacenamiento bloqueado */ }
    return Object.prototype.hasOwnProperty.call(memoryStore, key) ? memoryStore[key] : null;
  }
  function storeSet(key, value) {
    memoryStore[key] = value;
    try { window.localStorage.setItem(key, value); } catch (_error) { /* modo privado */ }
  }
  function storeDel(key) {
    delete memoryStore[key];
    try { window.localStorage.removeItem(key); } catch (_error) { /* modo privado */ }
  }
  function makeId() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") return window.crypto.randomUUID();
    var out = "";
    for (var i = 0; i < 32; i += 1) out += Math.floor(Math.random() * 16).toString(16);
    return out.slice(0, 8) + "-" + out.slice(8, 12) + "-4" + out.slice(13, 16) + "-a" + out.slice(17, 20) + "-" + out.slice(20, 32);
  }
  function ensureClientId() {
    if (clientId) return clientId;
    var saved = storeGet(clientKey);
    if (!saved) { saved = makeId(); storeSet(clientKey, saved); }
    clientId = saved;
    return clientId;
  }
  function h(tag, attrs, children) {
    var node = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (key) {
        var value = attrs[key];
        if (value === null || value === undefined || value === false) return;
        if (key === "class") node.className = value;
        else if (key === "text") node.textContent = value;
        else if (key === "dataset") Object.keys(value).forEach(function (k) { node.dataset[k] = value[k]; });
        else if (key === "on" && typeof value === "object") {
          Object.keys(value).forEach(function (evt) { node.addEventListener(evt, value[evt]); });
        }
        else if (value === true) node.setAttribute(key, "");
        else node.setAttribute(key, String(value));
      });
    }
    var kids = children || [];
    if (!Array.isArray(kids)) kids = [kids];
    kids.forEach(function (kid) {
      if (kid === null || kid === undefined || kid === false) return;
      if (Array.isArray(kid)) { kid.forEach(function (inner) { if (inner !== null && inner !== undefined) node.append(inner.nodeType ? inner : document.createTextNode(String(inner))); }); return; }
      node.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
    });
    return node;
  }
  function formatBytes(size) {
    var n = Number(size) || 0;
    if (n < 1024) return n + " B";
    if (n < 1024 * 1024) return (n / 1024).toFixed(n < 10240 ? 1 : 0) + " KB";
    return (n / (1024 * 1024)).toFixed(n < 10485760 ? 1 : 0) + " MB";
  }
  function fileToUpload(file) {
    return new Promise(function (resolve, reject) {
      var reader = new FileReader();
      reader.onload = function () {
        resolve({ name: file.name || "archivo", type: file.type || "application/octet-stream", size: file.size || 0, data: String(reader.result || "") });
      };
      reader.onerror = function () { reject(new Error("No se pudo leer " + (file.name || "el archivo"))); };
      reader.readAsDataURL(file);
    });
  }
  function optionLabel(field, value) {
    var option = (field.options || []).filter(function (item) { return String(item.value) === String(value); })[0];
    return option ? option.label : String(value);
  }
  function markField(field, isGroup) {
    return h(isGroup ? "fieldset" : "div", { class: "field", id: "fieldwrap_" + field.id, dataset: { fieldId: field.id } });
  }
  function labelBits(field) {
    return [
      field.label || field.id,
      field.required ? null : h("span", { class: "optional", text: " (opcional)" })
    ];
  }
  function makeShell(field) {
    var groupTypes = ["radio", "multiselect", "rating", "file", "image", "audio", "video", "camera", "motion", "location", "signature"];
    var isGroup = groupTypes.indexOf(field.type) >= 0;
    var wrapper = markField(field, isGroup);
    var inputId = "field_" + field.id;
    var helpId = "help_" + field.id;
    var errorId = "err_" + field.id;
    var labelNode;
    if (isGroup) labelNode = h("legend", { class: "field-label" }, labelBits(field));
    else labelNode = h("label", { class: "field-label", for: inputId }, labelBits(field));
    wrapper.append(labelNode);
    var helpNode = null;
    if (field.help) {
      helpNode = h("p", { class: "field-help", id: helpId, text: field.help });
      wrapper.append(helpNode);
    }
    var errorNode = h("p", { class: "field-error", id: errorId, role: "alert", hidden: true });
    var shell = {
      wrapper: wrapper, inputId: inputId, helpId: helpId, errorId: errorId,
      errorNode: errorNode, isGroup: isGroup, describedBy: "",
      controls: [], touched: false, errorVisible: false
    };
    shell.describedBy = [field.help ? helpId : null, errorId].filter(Boolean).join(" ");
    shell.setError = function (message) {
      shell.errorVisible = true;
      shell.errorNode.textContent = message || "";
      shell.errorNode.hidden = !message;
      wrapper.classList.toggle("field-invalid", Boolean(message));
      shell.controls.forEach(function (control) {
        if (message) control.setAttribute("aria-invalid", "true");
        else control.removeAttribute("aria-invalid");
      });
    };
    shell.clearError = function () { shell.setError(""); };
    shell.showError = function (message) { shell.setError(message); return message; };
    shell.appendError = function () { wrapper.append(errorNode); };
    shell.attachInput = function (element) {
      shell.controls.push(element);
      if (shell.describedBy) element.setAttribute("aria-describedby", shell.describedBy);
      if (field.required) element.setAttribute("aria-required", "true");
    };
    return shell;
  }

  function isEmpty(value) {
    if (value === null || value === undefined) return true;
    if (typeof value === "string") return value.trim() === "";
    if (Array.isArray(value)) return value.length === 0;
    return false;
  }
  function registerDraftEvents(shell) {
    shell.wrapper.addEventListener("input", function () {
      dirty = true;
      if (shell.errorVisible) shell.clearError();
      scheduleDraft();
    });
    shell.wrapper.addEventListener("change", function () {
      dirty = true;
      if (shell.errorVisible) shell.clearError();
      scheduleDraft();
    });
    shell.wrapper.addEventListener("focusout", function () {
      if (!shell.touched) { shell.touched = true; return; }
      if (shell.validate && !submitting) {
        var message = shell.validate();
        if (message) shell.setError(message);
      }
    });
  }
  function setAria(shell, element) {
    shell.attachInput(element);
    if (element.id !== shell.inputId && shell.isGroup) {
      // Los grupos usan su propio id por opcion; el label/legend ya los nombra.
    }
    return element;
  }

  function createScalarField(field) {
    var shell = makeShell(field);
    var wrapper = shell.wrapper;
    var type = field.type;
    var id = shell.inputId;
    var input = null;
    var output = null;
    var charCounter = null;
    var inputElements = [];
    var optionInputs = [];
    var getter = null;
    var setter = null;
    var draftable = true;
    var maxLength = field.max_length ? Number(field.max_length) : 0;

    function commonInput(attrs) {
      var element = h("input", attrs);
      shell.attachInput(element);
      inputElements.push(element);
      return element;
    }
    function addHelpAndError() {
      return shell.appendError();
    }

    if (type === "textarea") {
      input = h("textarea", {
        class: "input textarea", id: id, name: field.id,
        rows: field.rows || 4, placeholder: field.placeholder || null,
        minlength: field.min_length || null, maxlength: field.max_length || null,
        autocomplete: field.autocomplete || null
      });
      setAria(shell, input);
      wrapper.append(input);
      if (maxLength) {
        charCounter = h("span", { class: "char-count", "aria-live": "polite" });
        wrapper.append(charCounter);
      }
      getter = function () { return input.value; };
      setter = function (value) { input.value = value == null ? "" : String(value); };
      input.addEventListener("input", function () {
        if (charCounter) charCounter.textContent = input.value.length + " / " + maxLength;
      });
    } else if (type === "select") {
      input = h("select", { class: "select", id: id, name: field.id });
      shell.attachInput(input);
      inputElements.push(input);
      input.append(h("option", { value: "", text: field.required ? "Elegí una opción" : "Sin selección" }));
      (field.options || []).forEach(function (option) {
        input.append(h("option", { value: String(option.value), text: option.label }));
      });
      wrapper.append(input);
      getter = function () { return input.value; };
      setter = function (value) { input.value = value == null ? "" : String(value); };
    } else if (type === "radio" || type === "rating") {
      var list = h("div", { class: type === "rating" ? "rating-list" : "choice-list" });
      var choices = type === "rating"
        ? Array.from({ length: Math.max(0, Number(field.max || 5) - Number(field.min || 1) + 1) }, function (_, index) { return { value: Number(field.min || 1) + index, label: String(Number(field.min || 1) + index) }; })
        : (field.options || []);
      choices.forEach(function (option, index) {
        var inputId = id + "_" + index;
        var radio = h("input", { type: "radio", id: inputId, name: field.id, value: String(option.value) });
        shell.attachInput(radio);
        optionInputs.push(radio);
        if (type === "rating") {
          list.append(h("label", { class: "rating-choice", for: inputId }, [radio, h("span", { text: String(option.label) })]));
        } else {
          list.append(h("label", { class: "choice", for: inputId }, [radio, h("span", { text: String(option.label) })]));
        }
      });
      wrapper.append(list);
      getter = function () {
        var picked = optionInputs.filter(function (item) { return item.checked; })[0];
        return picked ? picked.value : "";
      };
      setter = function (value) {
        optionInputs.forEach(function (item) { item.checked = String(item.value) === String(value); });
      };
      if (type === "rating") {
        getter = function () {
          var picked = optionInputs.filter(function (item) { return item.checked; })[0];
          return picked ? Number(picked.value) : null;
        };
      }
    } else if (type === "multiselect") {
      var group = h("div", { class: "choice-list" });
      (field.options || []).forEach(function (option, index) {
        var inputId = id + "_" + index;
        var box = h("input", { type: "checkbox", id: inputId, name: field.id, value: String(option.value) });
        shell.attachInput(box);
        optionInputs.push(box);
        group.append(h("label", { class: "choice", for: inputId }, [box, h("span", { text: String(option.label) })]));
      });
      wrapper.append(group);
      getter = function () { return optionInputs.filter(function (item) { return item.checked; }).map(function (item) { return item.value; }); };
      setter = function (value) {
        var wanted = Array.isArray(value) ? value.map(String) : [];
        optionInputs.forEach(function (item) { item.checked = wanted.indexOf(String(item.value)) >= 0; });
      };
    } else if (type === "checkbox") {
      input = h("input", { type: "checkbox", id: id, name: field.id });
      shell.attachInput(input);
      inputElements.push(input);
      wrapper.append(h("label", { class: "checkbox-row", for: id }, [input, h("span", { text: field.label || field.id })]));
      // El label visible ya es el de la casilla; se evita duplicarlo.
      var labelNode = wrapper.querySelector("label.field-label");
      if (labelNode) labelNode.remove();
      wrapper.dataset.hideLabel = "1";
      getter = function () { return input.checked; };
      setter = function (value) { input.checked = Boolean(value); };
    } else if (type === "number") {
      input = commonInput({
        type: "number", class: "input", id: id, name: field.id,
        placeholder: field.placeholder || null, min: field.min !== undefined ? field.min : null,
        max: field.max !== undefined ? field.max : null, step: field.step !== undefined ? field.step : "any",
        inputmode: field.inputmode || "decimal", autocomplete: field.autocomplete || null
      });
      wrapper.append(input);
      getter = function () {
        if (input.value === "") return null;
        var n = Number(input.value);
        return Number.isFinite(n) ? n : null;
      };
      setter = function (value) { input.value = value == null ? "" : String(value); };
    } else if (type === "range") {
      var row = h("div", { class: "range-row" });
      input = commonInput({ type: "range", class: "input", id: id, name: field.id, min: field.min !== undefined ? field.min : 0, max: field.max !== undefined ? field.max : 100, step: field.step !== undefined ? field.step : 1 });
      output = h("output", { class: "range-output", for: id, text: String(field.default !== undefined ? field.default : (field.min !== undefined ? field.min : 0)) });
      row.append(input, output);
      wrapper.append(row);
      input.addEventListener("input", function () { output.textContent = input.value; });
      getter = function () { return input.value === "" ? null : Number(input.value); };
      setter = function (value) { if (value !== null && value !== undefined) { input.value = String(value); output.textContent = input.value; } };
    } else if (type === "color") {
      input = commonInput({ type: "color", class: "input", id: id, name: field.id, value: field.default || "#0f766e" });
      input.style.height = "52px";
      input.style.padding = "4px";
      wrapper.append(input);
      getter = function () { return input.value; };
      setter = function (value) { if (value) input.value = String(value); };
    } else if (type === "date" || type === "time" || type === "datetime-local") {
      input = commonInput({ type: type, class: "input", id: id, name: field.id, autocomplete: field.autocomplete || null });
      wrapper.append(input);
      getter = function () { return input.value; };
      setter = function (value) { input.value = value == null ? "" : String(value); };
    } else if (type === "password") {
      input = commonInput({ type: "password", class: "input", id: id, name: field.id, placeholder: field.placeholder || null, autocomplete: field.autocomplete || "current-password", minlength: field.min_length || null, maxlength: field.max_length || null });
      wrapper.append(input);
      getter = function () { return input.value; };
      setter = function (value) { input.value = value == null ? "" : String(value); };
    } else {
      var inputType = (type === "email" || type === "url" || type === "tel") ? type : "text";
      var attrs = { type: inputType, class: "input", id: id, name: field.id, placeholder: field.placeholder || null, autocomplete: field.autocomplete || null, minlength: field.min_length || null, maxlength: field.max_length || null };
      if (inputType === "url") attrs.inputmode = "url";
      if (inputType === "email") attrs.inputmode = "email";
      if (inputType === "tel") attrs.inputmode = "tel";
      input = commonInput(attrs);
      wrapper.append(input);
      if (maxLength) {
        charCounter = h("span", { class: "char-count", "aria-live": "polite" });
        wrapper.append(charCounter);
        input.addEventListener("input", function () { charCounter.textContent = input.value.length + " / " + maxLength; });
      }
      getter = function () { return input.value; };
      setter = function (value) { input.value = value == null ? "" : String(value); };
    }
    addHelpAndError();
    if (field.default !== undefined && setter) {
      if (!(type === "checkbox" && typeof field.default !== "boolean")) {
        if (!(type === "color" && input && input.value)) setter(field.default);
      }
    }
    if (type === "checkbox" && field.default === true) input.checked = true;
    if (type === "textarea" && charCounter) charCounter.textContent = input.value.length + " / " + maxLength;
    if (type === "range" && output) output.textContent = input.value;

    function validate() {
      var value = getter ? getter() : null;
      if (type === "checkbox") {
        if (field.required && !value) return "Marcá esta opción para continuar.";
        return null;
      }
      if (type === "multiselect") {
        if (field.required && (!value || value.length === 0)) return "Elegí al menos una opción.";
        return null;
      }
      if (type === "select" || type === "radio") {
        if (field.required && !value) return "Elegí una opción.";
        return null;
      }
      if (isEmpty(value)) {
        if (field.required) return "Completá este campo.";
        return null;
      }
      if (type === "number" || type === "range" || type === "rating") {
        if (typeof value !== "number" || !Number.isFinite(value)) return "Ingresá un número válido.";
        if (field.min !== undefined && value < Number(field.min)) return "El valor mínimo es " + field.min + ".";
        if (field.max !== undefined && value > Number(field.max)) return "El valor máximo es " + field.max + ".";
        if (type === "number" && field.step !== undefined && Number(field.step) > 0) {
          var base = Number(field.min || 0);
          var ratio = (value - base) / Number(field.step);
          if (Math.abs(ratio - Math.round(ratio)) > 1e-6) return "Usá pasos de " + field.step + ".";
        }
        return null;
      }
      if (typeof value === "string") {
        if (field.min_length !== undefined && value.length < Number(field.min_length)) return "Debe tener al menos " + field.min_length + " caracteres.";
        if (field.max_length !== undefined && value.length > Number(field.max_length)) return "No puede superar " + field.max_length + " caracteres.";
        if (field.pattern) {
          try { if (!new RegExp(field.pattern).test(value)) return "El formato no es válido."; } catch (_error) { /* pattern inválido en cliente: la autoridad es el servidor */ }
        }
        if (type === "email" && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(value)) return "Ingresá un correo válido.";
        if (type === "url" && !/^https?:\/\/[^\s]+$/i.test(value)) return "Ingresá una URL válida (http:// o https://).";
      }
      if (type === "color" && !/^#[0-9a-f]{6}$/i.test(String(value))) return "Elegí un color válido.";
      return null;
    }

    shell.validate = validate;
    shell.getValue = function () { return Promise.resolve(getter ? getter() : null); };
    shell.getDraft = function () {
      if (!draftable) return undefined;
      if (type === "password") return undefined;
      return getter ? getter() : undefined;
    };
    shell.setDraft = function (value) {
      if (type === "password") return;
      if (setter) setter(value);
    };
    shell.focus = function () {
      var target = input || inputElements[0] || optionInputs[0];
      if (target) target.focus();
    };
    shell.input = input;
    shell.type = type;
    shell.draftable = draftable;
    registerDraftEvents(shell);
    return shell;
  }

  function createFileManager(field, options) {
    var shell = options.shell;
    var wrapper = shell.wrapper;
    var id = shell.inputId + "_file";
    var accept = options.accept || field.accept || null;
    var multiple = Boolean(options.multiple);
    var maxFiles = Math.max(1, Number(options.maxFiles || field.max_files || 1));
    var maxMb = Number(options.maxMb || field.max_mb || 20);
    var files = [];
    var urls = [];
    var hint = h("p", { class: "file-hint", text: options.hint || (multiple ? "Podés adjuntar varios archivos" : "Un archivo") + " · máximo " + maxFiles + " · hasta " + maxMb + " MB por archivo" });
    var input = h("input", {
      type: "file", class: "file-input", id: id, name: field.id,
      accept: accept || null, multiple: multiple || null
    });
    if (options.capture) input.setAttribute("capture", options.capture);
    var drop = h("div", { class: "file-drop" }, [hint, input]);
    var list = h("div", { class: "file-list", id: shell.inputId + "_list" });
    wrapper.append(drop, list);
    shell.attachInput(input);
    function clearUrls() { urls.forEach(function (url) { try { URL.revokeObjectURL(url); } catch (_error) { /* noop */ } }); urls = []; }
    function render() {
      list.textContent = "";
      files.forEach(function (file, index) {
        var thumb = null;
        if (String(file.type || "").indexOf("image/") === 0) {
          try {
            var url = URL.createObjectURL(file);
            urls.push(url);
            thumb = h("img", { class: "file-thumb", src: url, alt: "" });
          } catch (_error) { thumb = null; }
        }
        list.append(h("div", { class: "file-chip" }, [
          thumb,
          h("div", { class: "file-meta" }, [h("span", { class: "file-name", text: file.name || "archivo" }), h("span", { class: "file-size", text: formatBytes(file.size) })]),
          h("button", { type: "button", class: "file-remove", "aria-label": "Quitar " + (file.name || "archivo"), on: { click: function () { files.splice(index, 1); clearUrls(); render(); markDirty(); } } }, "Quitar")
        ]));
      });
      if (!files.length) list.append(h("span", { class: "file-hint", text: "Sin archivos seleccionados." }));
    }
    function addFiles(incoming) {
      var incomingList = Array.from(incoming || []);
      if (!incomingList.length) return;
      shell.clearError();
      if (!multiple) { files.length = 0; clearUrls(); }
      for (var i = 0; i < incomingList.length; i += 1) {
        var file = incomingList[i];
        if (file.size > maxMb * 1024 * 1024) {
          shell.setError("El archivo supera el máximo de " + maxMb + " MB.");
          continue;
        }
        if (files.length >= maxFiles) {
          shell.setError("Se admiten como máximo " + maxFiles + " archivo(s).");
          break;
        }
        files.push(file);
      }
      render();
      markDirty();
    }
    input.addEventListener("change", function () { addFiles(input.files); input.value = ""; });
    ["dragenter", "dragover"].forEach(function (evt) {
      drop.addEventListener(evt, function (event) { event.preventDefault(); drop.classList.add("is-dragover"); });
    });
    ["dragleave", "drop"].forEach(function (evt) {
      drop.addEventListener(evt, function (event) { event.preventDefault(); drop.classList.remove("is-dragover"); });
    });
    drop.addEventListener("drop", function (event) {
      if (event.dataTransfer && event.dataTransfer.files) addFiles(event.dataTransfer.files);
    });
    function validate() {
      if (field.required && files.length === 0) return options.requiredMessage || "Adjuntá al menos un archivo.";
      if (files.length > maxFiles) return "Se admiten como máximo " + maxFiles + " archivo(s).";
      return null;
    }
    shell.validate = validate;
    shell.getValue = function () { return Promise.all(files.map(fileToUpload)).then(function (items) { return items; }); };
    shell.getDraft = function () { return undefined; };
    shell.setDraft = function () { /* los archivos no se persisten en el borrador local */ };
    shell.draftable = false;
    shell.focus = function () { input.focus(); };
    shell.files = files;
    shell.input = input;
    shell.renderFiles = render;
    shell.manager = { addFiles: addFiles, files: files, maxFiles: maxFiles, maxMb: maxMb, destroyUrls: clearUrls };
    render();
    return shell;
  }

  function createFileField(field) {
    var shell = makeShell(field);
    createFileManager(field, {
      shell: shell,
      accept: field.accept,
      multiple: Boolean(field.multiple),
      maxFiles: field.max_files || 1,
      maxMb: field.max_mb || 20,
      capture: field.capture ? "environment" : null,
      hint: field.type === "image" ? "Imágenes · hasta " + (field.max_mb || 20) + " MB" : (field.type === "audio" ? "Audio · hasta " + (field.max_mb || 20) + " MB" : "Archivos · hasta " + (field.max_mb || 20) + " MB")
    });
    shell.appendError();
    registerDraftEvents(shell);
    return shell;
  }

  function createAudioField(field) {
    var shell = makeShell(field);
    var wrapper = shell.wrapper;
    var mode = field.mode || "both";
    var actions = h("div", { class: "media-actions" });
    var note = h("p", { class: "media-note" });
    var recording = null;
    var recorder = null;
    var stream = null;
    var chunks = [];
    var timer = null;
    var startedAt = 0;
    var fileManager = null;
    var isSecure = (window.isSecureContext !== false);
    var canRecord = Boolean(mode !== "upload" && isSecure && navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.MediaRecorder);
    if (canRecord) {
      var recordButton = h("button", { type: "button", class: "btn btn-secondary btn-small", on: { click: function () { toggleRecording(); } } }, "Grabar audio");
      actions.append(recordButton);
      note.textContent = "Grabá desde el micrófono o subí un archivo de audio.";
      wrapper.append(actions, note);
    } else if (mode !== "upload") {
      note.textContent = "La grabación en vivo necesita HTTPS (o localhost) y un navegador compatible. Podés subir un archivo de audio.";
      wrapper.append(note);
    }
    function stopStream() {
      if (stream) stream.getTracks().forEach(function (track) { try { track.stop(); } catch (_error) { /* noop */ } });
      stream = null;
    }
    function tick() {
      var elapsed = (Date.now() - startedAt) / 1000;
      if (elapsed >= (field.max_seconds || 120)) { if (recorder) recorder.stop(); return; }
      note.innerHTML = "";
      note.append(h("span", { class: "recording", text: "Grabando " + elapsed.toFixed(1) + " s" }));
    }
    function toggleRecording() {
      if (recording) {
        if (recorder && recorder.state !== "inactive") recorder.stop();
        return;
      }
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || !window.MediaRecorder) {
        shell.showError("Este navegador no permite grabar audio. Subí un archivo de audio.");
        return;
      }
      navigator.mediaDevices.getUserMedia({ audio: true }).then(function (mediaStream) {
        try {
          stream = mediaStream;
          var preferred = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"];
          var mimeType = "";
          for (var i = 0; i < preferred.length; i += 1) { if (!window.MediaRecorder.isTypeSupported || window.MediaRecorder.isTypeSupported(preferred[i])) { mimeType = preferred[i]; break; } }
          recorder = mimeType ? new MediaRecorder(stream, { mimeType: mimeType }) : new MediaRecorder(stream);
          chunks = [];
          recording = true;
          startedAt = Date.now();
          actions.textContent = "";
          actions.append(h("button", { type: "button", class: "btn btn-primary btn-small", on: { click: function () { recorder.stop(); } } }, "Detener y adjuntar"));
          timer = window.setInterval(tick, 200);
          tick();
          recorder.addEventListener("dataavailable", function (event) { if (event.data && event.data.size) chunks.push(event.data); });
          recorder.addEventListener("stop", function () {
            window.clearInterval(timer);
            recording = false;
            var mime = recorder.mimeType || "audio/webm";
            var ext = mime.indexOf("mp4") >= 0 ? "m4a" : (mime.indexOf("ogg") >= 0 ? "ogg" : "webm");
            var blob = new Blob(chunks, { type: mime });
            stopStream();
            actions.textContent = "";
            actions.append(h("button", { type: "button", class: "btn btn-secondary btn-small", on: { click: toggleRecording } }, "Grabar audio"));
            if (blob.size > 0) {
              fileManager.manager.addFiles([new File([blob], "audio-" + Date.now() + "." + ext, { type: mime })]);
              note.textContent = "Audio grabado y listo para enviar.";
            }
          });
          recorder.start();
        } catch (error) {
          stopStream();
          shell.showError("No se pudo iniciar la grabación.");
        }
      }).catch(function () {
        shell.showError("No se pudo acceder al micrófono. Revisá el permiso del navegador o subí un archivo.");
      });
    }
    fileManager = createFileManager(field, {
      shell: shell,
      accept: field.accept || "audio/*",
      multiple: Boolean(field.multiple),
      maxFiles: field.max_files || 1,
      maxMb: field.max_mb || 20,
      hint: "Audio · hasta " + (field.max_mb || 20) + " MB"
    });
    shell.appendError();
    shell.validate = function () {
      if (field.required && fileManager.files.length === 0) return "Grabá o adjuntá un audio.";
      return null;
    };
    shell.getValue = fileManager.getValue;
    shell.focus = fileManager.focus;
    shell.draftable = false;
    return shell;
  }

  function createCameraField(field) {
    var shell = makeShell(field);
    var wrapper = shell.wrapper;
    var mode = field.mode || "photo";
    var fileManager = null;
    var stream = null;
    var recorder = null;
    var discarding = false;
    var chunks = [];
    var video = h("video", { class: "camera-video", playsinline: true, muted: true, autoplay: true });
    var preview = h("div", { class: "camera-preview", hidden: true });
    var openButton = h("button", { type: "button", class: "btn btn-secondary btn-small" }, "Abrir cámara");
    var photoButton = h("button", { type: "button", class: "btn btn-primary btn-small", hidden: mode === "video" }, "Tomar foto");
    var videoButton = h("button", { type: "button", class: "btn btn-primary btn-small", hidden: mode === "photo" }, "Grabar video");
    var closeButton = h("button", { type: "button", class: "btn btn-secondary btn-small" }, "Cerrar cámara");
    var note = h("p", { class: "media-note" });
    var actionRow = h("div", { class: "media-actions" }, [openButton, photoButton, videoButton, closeButton]);
    photoButton.hidden = mode === "video";
    videoButton.hidden = mode === "photo";
    preview.hidden = true;
    preview.append(video);
    wrapper.append(note, preview, actionRow);

    function updateButtons() {
      closeButton.hidden = !stream;
      photoButton.hidden = !stream || mode === "video";
      videoButton.hidden = !stream || mode === "photo";
      openButton.hidden = Boolean(stream);
    }
    function stopStream(discard) {
      var active = recorder;
      recorder = null;
      if (active && active.state && active.state !== "inactive") {
        discarding = Boolean(discard);
        try { active.stop(); } catch (_error) { /* noop */ }
      }
      if (stream) stream.getTracks().forEach(function (track) { try { track.stop(); } catch (_error) { /* noop */ } });
      stream = null;
      video.srcObject = null;
      preview.hidden = true;
      updateButtons();
    }
    function addBlob(blob, prefix, extension) {
      fileManager.manager.addFiles([new File([blob], prefix + "-" + Date.now() + "." + extension, { type: blob.type || "application/octet-stream" })]);
      stopStream();
      note.textContent = "Captura adjuntada. Podés abrir la cámara de nuevo si querés otra.";
    }
    function openCamera() {
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        note.textContent = "Este navegador no expone la cámara en vivo (se necesita HTTPS o localhost). Usá el selector de archivos o la cámara del sistema.";
        return;
      }
      var constraints = { video: { facingMode: field.facing || "environment" }, audio: mode !== "photo" };
      navigator.mediaDevices.getUserMedia(constraints).catch(function () {
        return navigator.mediaDevices.getUserMedia({ video: { facingMode: field.facing || "environment" }, audio: false });
      }).then(function (mediaStream) {
        stream = mediaStream;
        video.srcObject = stream;
        preview.hidden = false;
        videoButton.textContent = "Grabar video";
        videoButton.disabled = false;
        discarding = false;
        updateButtons();
        if (mode !== "photo" && !(window.MediaRecorder)) {
          videoButton.disabled = true;
          note.textContent = "Este navegador no permite grabar video; podés tomar una foto o subir un archivo.";
        }
        var playback = video.play();
        if (playback && playback.catch) playback.catch(function () { /* autoplay bloqueado */ });
      }).catch(function () {
        stream = null;
        preview.hidden = true;
        updateButtons();
        shell.showError("No se pudo acceder a la cámara. Revisá el permiso o subí un archivo.");
      });
    }
    function takePhoto() {
      if (!stream || !video.videoWidth) return;
      var canvas = document.createElement("canvas");
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      var ctx = canvas.getContext("2d");
      if (!ctx) return;
      ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
      canvas.toBlob(function (blob) { if (blob) addBlob(blob, "foto", "jpg"); }, "image/jpeg", 0.92);
    }
    function toggleVideo() {
      if (recorder && recorder.state && recorder.state !== "inactive") {
        recorder.stop();
        return;
      }
      if (!stream) return;
      if (!window.MediaRecorder) { shell.showError("Este navegador no permite grabar video."); return; }
      try {
        var mime = "";
        ["video/webm;codecs=vp9", "video/webm;codecs=vp8", "video/webm", "video/mp4"].forEach(function (candidate) {
          if (!mime && (!window.MediaRecorder.isTypeSupported || window.MediaRecorder.isTypeSupported(candidate))) mime = candidate;
        });
        recorder = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
        chunks = [];
        var activeRecorder = recorder;
        activeRecorder.addEventListener("dataavailable", function (event) { if (event.data && event.data.size) chunks.push(event.data); });
        activeRecorder.addEventListener("stop", function () {
          var blobType = activeRecorder.mimeType || "video/webm";
          var ext = blobType.indexOf("mp4") >= 0 ? "mp4" : "webm";
          var blob = new Blob(chunks, { type: blobType });
          if (recorder === activeRecorder) recorder = null;
          videoButton.textContent = "Grabar video";
          if (discarding) {
            discarding = false;
            stopStream(true);
            return;
          }
          if (blob.size) addBlob(blob, "video", ext);
          else stopStream();
        });
        activeRecorder.start();
        videoButton.textContent = "Detener video";
        note.textContent = "Grabando video…";
      } catch (_error) {
        shell.showError("No se pudo iniciar la grabación de video.");
      }
    }
    openButton.addEventListener("click", openCamera);
    photoButton.addEventListener("click", takePhoto);
    videoButton.addEventListener("click", toggleVideo);
    closeButton.addEventListener("click", function () { stopStream(true); note.textContent = ""; });

    fileManager = createFileManager(field, {
      shell: shell,
      accept: field.accept || "image/*,video/*",
      multiple: Boolean(field.multiple),
      maxFiles: field.max_files || 1,
      maxMb: field.max_mb || 20,
      capture: "environment",
      hint: "También podés elegir un archivo o usar la cámara del sistema (" + (mode === "photo" ? "foto" : mode === "video" ? "video" : "foto o video") + ")."
    });
    shell.appendError();
    updateButtons();
    shell.validate = function () {
      if (field.required && fileManager.files.length === 0) return "Tomá una foto/video o adjuntá un archivo.";
      return null;
    };
    shell.getValue = fileManager.getValue;
    shell.focus = fileManager.focus;
    shell.draftable = false;
    shell.cleanup = function () { stopStream(true); };
    return shell;
  }

  function createMotionField(field) {
    var shell = makeShell(field);
    var wrapper = shell.wrapper;
    var mode = field.mode || "sensor";
    var sensorValue = null;
    var note = h("p", { class: "media-note" });
    var actions = h("div", { class: "media-actions" });
    var sensorButton = null;
    if (mode !== "video") {
      sensorButton = h("button", { type: "button", class: "btn btn-secondary btn-small" }, "Capturar movimiento");
      actions.append(sensorButton);
    }
    wrapper.append(actions, note);
    var fileManager = null;
    if (mode !== "sensor") {
      fileManager = createFileManager(field, {
        shell: shell,
        accept: "video/*",
        multiple: false,
        maxFiles: 1,
        maxMb: field.max_mb || 30,
        capture: "environment",
        hint: "Video de movimiento · hasta " + (field.max_mb || 30) + " MB"
      });
    }
    var duration = Number(field.duration_ms || 3000);
    function clearSensor() {
      sensorValue = null;
      if (sensorButton) sensorButton.hidden = false;
      if (fileManager) fileManager.files.length = 0;
    }
    function renderSensorNote() {
      if (sensorValue) {
        note.textContent = "Movimiento capturado: " + sensorValue.samples.length + " muestras en " + ((sensorValue.duration_ms || duration) / 1000).toFixed(1) + " s.";
        actions.textContent = "";
        actions.append(h("button", { type: "button", class: "btn btn-secondary btn-small", on: { click: function () { clearSensor(); if (fileManager) fileManager.renderFiles(); note.textContent = ""; if (sensorButton) actions.append(sensorButton); } } }, "Quitar captura"));
      }
    }
    function capture() {
      if (!window.DeviceMotionEvent) {
        note.textContent = "Este dispositivo no expone sensores de movimiento. Usá el video si está habilitado o abrí el formulario en un móvil.";
        return;
      }
      var start = function () {
        var samples = [];
        var startedAt = Date.now();
        note.textContent = "Capturando movimiento…";
        if (sensorButton) sensorButton.disabled = true;
        function onMotion(event) {
          try {
            var acceleration = event.accelerationIncludingGravity || event.acceleration || {};
            var rotation = event.rotationRate || {};
            samples.push({
              t: Math.round(performance.now()),
              ax: Number(acceleration.x) || 0, ay: Number(acceleration.y) || 0, az: Number(acceleration.z) || 0,
              gx: Number(rotation.alpha) || 0, gy: Number(rotation.beta) || 0, gz: Number(rotation.gamma) || 0
            });
          } catch (_error) { /* muestra ignorada */ }
        }
        window.addEventListener("devicemotion", onMotion);
        window.setTimeout(function () {
          window.removeEventListener("devicemotion", onMotion);
          if (sensorButton) sensorButton.disabled = false;
          if (!samples.length) {
            note.textContent = "No se recibieron datos de movimiento. Probá con otra orientación del dispositivo.";
            return;
          }
          sensorValue = { samples: samples, duration_ms: Date.now() - startedAt, captured_at: new Date().toISOString() };
          renderSensorNote();
          shell.clearError();
        }, duration);
      };
      if (typeof window.DeviceMotionEvent.requestPermission === "function") {
        window.DeviceMotionEvent.requestPermission().then(function (result) {
          if (result === "granted") start();
          else note.textContent = "Permiso de movimiento denegado. Podés habilitarlo desde la configuración del navegador.";
        }).catch(function () { note.textContent = "No se pudo pedir permiso para el sensor de movimiento."; });
      } else {
        start();
      }
    }
    if (sensorButton) sensorButton.addEventListener("click", capture);
    shell.appendError();
    shell.validate = function () {
      var hasSensor = Boolean(sensorValue && sensorValue.samples && sensorValue.samples.length);
      var hasFiles = Boolean(fileManager && fileManager.files.length);
      if (field.required && !hasSensor && !hasFiles) return "Capturá movimiento o adjuntá un video.";
      return null;
    };
    shell.getValue = function () {
      if (sensorValue) return Promise.resolve({ kind: "sensor", samples: sensorValue.samples, duration_ms: sensorValue.duration_ms, captured_at: sensorValue.captured_at });
      if (fileManager && fileManager.files.length) {
        return fileManager.getValue().then(function (items) { return { kind: "video", files: items }; });
      }
      return Promise.resolve(null);
    };
    shell.getDraft = function () { return undefined; };
    shell.setDraft = function () {};
    shell.draftable = false;
    shell.focus = function () { if (sensorButton) sensorButton.focus(); else if (fileManager) fileManager.focus(); };
    return shell;
  }

  function createLocationField(field) {
    var shell = makeShell(field);
    var wrapper = shell.wrapper;
    var latInput = h("input", { type: "number", class: "input", id: shell.inputId + "_lat", step: "any", placeholder: "Latitud", inputmode: "decimal", "aria-label": "Latitud" });
    var lngInput = h("input", { type: "number", class: "input", id: shell.inputId + "_lng", step: "any", placeholder: "Longitud", inputmode: "decimal", "aria-label": "Longitud" });
    var row = h("div", { class: "field-row" }, [latInput, lngInput]);
    var actions = h("div", { class: "media-actions" }, [
      h("button", { type: "button", class: "btn btn-secondary btn-small", on: { click: locate } }, "Usar mi ubicación")
    ]);
    var note = h("p", { class: "media-note" });
    wrapper.append(actions, note, row);
    shell.attachInput(latInput);
    shell.attachInput(lngInput);
    function setLocation(lat, lng) {
      latInput.value = String(Number(lat.toFixed(6)));
      lngInput.value = String(Number(lng.toFixed(6)));
    }
    function locate() {
      if (!navigator.geolocation) { shell.showError("Este navegador no soporta geolocalización."); return; }
      note.textContent = "Obteniendo ubicación…";
      navigator.geolocation.getCurrentPosition(function (position) {
        setLocation(position.coords.latitude, position.coords.longitude);
        note.textContent = "Ubicación obtenida.";
        shell.clearError();
      }, function () {
        note.textContent = "No se pudo obtener la ubicación. Podés escribir latitud y longitud a mano.";
      }, { enableHighAccuracy: true, timeout: 15000, maximumAge: 60000 });
    }
    function value() {
      if (latInput.value === "" || lngInput.value === "") return null;
      var lat = Number(latInput.value);
      var lng = Number(lngInput.value);
      if (!Number.isFinite(lat) || !Number.isFinite(lng)) return null;
      return { lat: lat, lng: lng };
    }
    shell.validate = function () {
      var v = value();
      if (!v) return field.required ? "Indicá una ubicación." : null;
      if (v.lat < -90 || v.lat > 90 || v.lng < -180 || v.lng > 180) return "La latitud o longitud está fuera de rango.";
      return null;
    };
    shell.getValue = function () { return Promise.resolve(value()); };
    shell.getDraft = function () { return value(); };
    shell.setDraft = function (v) { if (v && typeof v === "object") setLocation(Number(v.lat), Number(v.lng)); };
    shell.draftable = true;
    shell.focus = function () { latInput.focus(); };
    shell.appendError();
    registerDraftEvents(shell);
    return shell;
  }

  function createSignatureField(field) {
    var shell = makeShell(field);
    var wrapper = shell.wrapper;
    var canvas = h("canvas", { class: "signature-canvas", id: shell.inputId, width: field.width || 600, height: field.height || 180, tabindex: "0", "aria-label": field.label || "Firma" });
    var ctx = canvas.getContext("2d");
    if (ctx) {
      ctx.lineWidth = 2.6;
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      ctx.strokeStyle = "#111827";
    }
    var hasInk = false;
    var drawing = false;
    function point(event) {
      var rect = canvas.getBoundingClientRect();
      var scaleX = canvas.width / Math.max(1, rect.width);
      var scaleY = canvas.height / Math.max(1, rect.height);
      return { x: (event.clientX - rect.left) * scaleX, y: (event.clientY - rect.top) * scaleY };
    }
    function start(event) {
      if (!ctx) return;
      drawing = true;
      hasInk = true;
      shell.clearError();
      var p = point(event);
      ctx.beginPath();
      ctx.moveTo(p.x, p.y);
      if (event.pointerId !== undefined && canvas.setPointerCapture) { try { canvas.setPointerCapture(event.pointerId); } catch (_error) { /* noop */ } }
      event.preventDefault();
    }
    function move(event) {
      if (!drawing || !ctx) return;
      var p = point(event);
      ctx.lineTo(p.x, p.y);
      ctx.stroke();
      event.preventDefault();
    }
    function end(event) {
      if (!drawing) return;
      drawing = false;
      if (event && event.pointerId !== undefined && canvas.releasePointerCapture) { try { canvas.releasePointerCapture(event.pointerId); } catch (_error) { /* noop */ } }
    }
    canvas.addEventListener("pointerdown", start);
    canvas.addEventListener("pointermove", move);
    canvas.addEventListener("pointerup", end);
    canvas.addEventListener("pointercancel", end);
    canvas.addEventListener("pointerleave", end);
    var clearButton = h("button", { type: "button", class: "btn btn-secondary btn-small", on: { click: function () {
      if (ctx) ctx.clearRect(0, 0, canvas.width, canvas.height);
      hasInk = false;
      shell.clearError();
    } } }, "Limpiar firma");
    wrapper.append(h("div", { class: "signature-wrap" }, [canvas]), h("div", { class: "signature-actions" }, [clearButton]));
    shell.attachInput(canvas);
    shell.validate = function () {
      if (field.required && !hasInk) return "Firmá en el recuadro.";
      return null;
    };
    shell.getValue = function () {
      if (!hasInk) return Promise.resolve(null);
      try { return Promise.resolve(canvas.toDataURL("image/png")); } catch (_error) { return Promise.resolve(null); }
    };
    shell.getDraft = function () { return undefined; };
    shell.setDraft = function () {};
    shell.draftable = false;
    shell.focus = function () { canvas.focus(); };
    shell.appendError();
    registerDraftEvents(shell);
    return shell;
  }

  function createField(field) {
    if (field.type === "file" || field.type === "image" || field.type === "video") return createFileField(field);
    if (field.type === "audio") return createAudioField(field);
    if (field.type === "camera") return createCameraField(field);
    if (field.type === "motion") return createMotionField(field);
    if (field.type === "location") return createLocationField(field);
    if (field.type === "signature") return createSignatureField(field);
    return createScalarField(field);
  }

  function markDirty() {
    dirty = true;
    scheduleDraft();
  }
  function scheduleDraft() {
    if (!autosave) return;
    if (saveTimer) window.clearTimeout(saveTimer);
    saveTimer = window.setTimeout(saveDraftNow, 1200);
  }
  function draftNote() {
    return document.getElementById("draft-note");
  }
  function saveDraftNow() {
    if (!autosave) return;
    var values = {};
    controllers.forEach(function (controller) {
      if (controller.draftable && typeof controller.getDraft === "function") {
        try {
          var value = controller.getDraft();
          if (value !== undefined) values[controller.field.id] = value;
        } catch (_error) { /* se omite */ }
      }
    });
    storeSet(draftKey, JSON.stringify({ savedAt: Date.now(), values: values }));
    var note = draftNote();
    if (note) {
      var date = new Date();
      note.textContent = "Borrador guardado " + date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    }
  }
  function restoreDraft() {
    if (!autosave) return false;
    var raw = storeGet(draftKey);
    if (!raw) return false;
    try {
      var draft = JSON.parse(raw);
      if (!draft || !draft.values) return false;
      controllers.forEach(function (controller) {
        var value = draft.values[controller.field.id];
        if (value !== undefined && typeof controller.setDraft === "function") controller.setDraft(value);
      });
      var note = draftNote();
      if (note) note.textContent = "Borrador restaurado";
      return true;
    } catch (_error) { return false; }
  }

  function formatUses(state) {
    if (!state || typeof state !== "object") return "";
    if (state.max_uses === 0) return "Usos ilimitados";
    if (state.uses_remaining === undefined || state.uses_remaining === null) return "";
    return "Usos disponibles: " + state.uses_remaining + " de " + state.max_uses;
  }
  function updateUses(state) {
    var box = document.getElementById("form-uses");
    if (box) box.textContent = formatUses(state);
  }
  function setConnection(online, message) {
    connectionNote.hidden = online;
    connectionNote.textContent = online ? "" : (message || "Sin conexión con el servidor. Tu borrador está guardado en este dispositivo; reintentá cuando vuelva la señal.");
  }
  function displayServerErrors(errors) {
    var list = [];
    Object.keys(errors || {}).forEach(function (fieldId) {
      var message = String(errors[fieldId] || "");
      if (!message) return;
      var controller = controllers.filter(function (item) { return item.field.id === fieldId; })[0];
      if (controller) {
        controller.setError(message);
        list.push({ field: controller.field, message: message, controller: controller });
      } else {
        list.push({ field: { id: fieldId, label: fieldId }, message: message, controller: null });
      }
    });
    if (list.length) showErrorSummary(list);
    return list;
  }
  function showErrorSummary(items) {
    var old = document.getElementById("error-summary");
    if (old) old.remove();
    if (!items.length) return;
    var box = h("div", { class: "summary-errors", id: "error-summary", role: "alert", tabindex: "-1" });
    box.append(h("strong", { text: "Revisá " + items.length + (items.length === 1 ? " campo" : " campos") + " antes de enviar." }));
    var ul = h("ul");
    items.forEach(function (item) {
      var link = h("a", { href: "#fieldwrap_" + item.field.id, text: item.field.label || item.field.id });
      link.addEventListener("click", function (event) {
        event.preventDefault();
        if (item.controller) { item.controller.focus(); item.controller.wrapper.scrollIntoView({ block: "center", behavior: "smooth" }); }
      });
      ul.append(h("li", {}, [link, ": " + item.message]));
    });
    box.append(ul);
    var formEl = document.getElementById("webform");
    if (formEl) formEl.insertBefore(box, formEl.firstChild);
    else root.prepend(box);
    box.focus();
  }
  function clearErrors() {
    var summary = document.getElementById("error-summary");
    if (summary) summary.remove();
    controllers.forEach(function (controller) { controller.clearError(); });
  }
  function collectValues() {
    return Promise.all(controllers.map(function (controller) {
      return Promise.resolve(controller.getValue()).then(function (value) { return [controller.field.id, value]; });
    })).then(function (pairs) {
      var values = {};
      pairs.forEach(function (pair) { values[pair[0]] = pair[1]; });
      return values;
    });
  }
  function pendingSubmission() {
    var raw = storeGet(pendingKey);
    if (raw) {
      try {
        var saved = JSON.parse(raw);
        if (saved && saved.submission_id && saved.client_id === ensureClientId() && (Date.now() - Number(saved.created_at || 0)) < 24 * 60 * 60 * 1000) return saved;
      } catch (_error) { /* se reemplaza */ }
    }
    var created = { submission_id: makeId(), client_id: ensureClientId(), started_at: Date.now(), created_at: Date.now() };
    storeSet(pendingKey, JSON.stringify(created));
    return created;
  }
  function clearPending() { storeDel(pendingKey); }

  function submitForm(event) {
    if (event) event.preventDefault();
    if (submitting) return;
    if (!currentState || !currentState.available) { showClosed(); return; }
    var found = [];
    controllers.forEach(function (controller) {
      var message = controller.validate ? controller.validate() : null;
      if (message) { controller.setError(message); found.push({ field: controller.field, message: message, controller: controller }); }
    });
    var summary = document.getElementById("error-summary");
    if (summary) summary.remove();
    if (found.length) { showErrorSummary(found); return; }
    var submitButton = document.getElementById("webform-submit");
    var pending = pendingSubmission();
    submitting = true;
    dirty = false;
    if (submitButton) {
      submitButton.disabled = true;
      submitButton.textContent = "Enviando…";
      submitButton.setAttribute("aria-busy", "true");
    }
    var status = document.getElementById("form-status");
    if (status) { status.textContent = ""; status.className = "form-status"; }
    collectValues().then(function (values) {
      var payload = {
        values: values,
        client_id: pending.client_id,
        submission_id: pending.submission_id,
        started_at: pending.started_at
      };
      var controller = window.AbortController ? new AbortController() : null;
      submitTimer = controller ? window.setTimeout(function () { controller.abort(); }, 120000) : null;
      return fetch(endpoints.submit, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
        cache: "no-store",
        signal: controller ? controller.signal : undefined
      });
    }).then(function (response) {
      if (submitTimer) window.clearTimeout(submitTimer);
      return response.json().catch(function () { return {}; }).then(function (data) {
        return { response: response, data: data };
      });
    }).then(function (result) {
      var response = result.response;
      var data = result.data || {};
      if (response.ok) {
        storeDel(draftKey);
        storeSet(receiptKey, JSON.stringify({ id: data.response_id, submitted_at: data.submitted_at, remaining: data.uses_remaining }));
        clearPending();
        if (data.state) currentState = data.state;
        submitting = false;
        rebootSubmitButton();
        showSuccess(data);
        return;
      }
      submitting = false;
      rebootSubmitButton();
      if (response.status === 422) {
        var errors = data.errors || (data.error && data.error.fields) || {};
        if (!Object.keys(errors).length) errors = { __form__: data.message || data.error && data.error.message || "Revisá la respuesta." };
        displayServerErrors(errors);
        return;
      }
      if (response.status === 409 || response.status === 410 || response.status === 403) {
        showClosed(data.message || data.error && data.error.message);
        return;
      }
      if (status) { status.textContent = data.message || data.error && data.error.message || "No se pudo enviar. Reintentá."; status.className = "form-status is-error"; }
    }).catch(function (error) {
      if (submitTimer) window.clearTimeout(submitTimer);
      submitting = false;
      rebootSubmitButton();
      setConnection(false, "Sin conexión o el servidor no respondió. Tu respuesta quedó guardada para reintentar; volvé a tocar Enviar.");
    });
  }
  function rebootSubmitButton() {
    var submitButton = document.getElementById("webform-submit");
    if (submitButton) {
      submitButton.disabled = false;
      submitButton.textContent = formDef.submit_label || "Enviar";
      submitButton.removeAttribute("aria-busy");
    }
  }
  function showClosed(message) {
    clearInterval(pollTimer);
    controllers.forEach(function (controller) { if (controller.cleanup) try { controller.cleanup(); } catch (_error) { /* noop */ } });
    root.textContent = "";
    var card = h("div", { class: "closed-card" }, [
      h("p", { class: "form-kicker", text: "Formulario" }),
      h("h2", { text: "Formulario cerrado" }),
      h("p", { class: "block-text", text: message || formDef.closed_message || "Este formulario ya no está disponible." })
    ]);
    root.append(card);
    var formUses = document.getElementById("form-uses");
    if (formUses) formUses.textContent = "";
    currentState.available = false;
  }
  function showSuccess(data) {
    clearInterval(pollTimer);
    root.textContent = "";
    var hasMore = data && data.available !== false && (data.uses_remaining === null || data.uses_remaining === undefined || Number(data.uses_remaining) > 0);
    var card = h("div", { class: "success-card" });
    card.append(h("span", { class: "success-mark", "aria-hidden": "true", text: "✓" }));
    card.append(h("h2", { text: formDef.success_message || "Respuesta recibida." }));
    card.append(h("p", { text: "Gracias. La respuesta quedó registrada." }));
    if (hasMore) {
      card.append(h("button", { type: "button", class: "btn btn-primary", on: { click: function () { window.location.reload(); } } }, "Enviar otra respuesta"));
    }
    root.append(card);
    var formUses = document.getElementById("form-uses");
    if (formUses) formUses.textContent = data && data.state ? formatUses(data.state) : (hasMore ? "Podés enviar otra respuesta." : "Formulario completado.");
    setConnection(true);
  }

  function buildForm() {
    root.textContent = "";
    controllers = [];
    serverErrors = {};
    var formEl = h("form", { id: "webform", class: "form-builder", novalidate: true });
    fields.forEach(function (field) {
      var controller = createField(field);
      controller.field = field;
      controllers.push(controller);
      formEl.append(controller.wrapper);
    });
    var actions = h("div", { class: "form-actions" });
    var submitButton = h("button", { type: "submit", class: "btn btn-primary", id: "webform-submit" }, formDef.submit_label || "Enviar");
    var draft = h("span", { class: "draft-note", id: "draft-note", "aria-live": "polite" });
    actions.append(submitButton, draft);
    formEl.append(actions);
    formEl.addEventListener("submit", submitForm);
    root.append(formEl);
    var receiptRaw = storeGet(receiptKey);
    if (receiptRaw) {
      try {
        var receipt = JSON.parse(receiptRaw);
        if (receipt && receipt.id) {
          var notice = h("p", { class: "notice", text: "Ya enviaste una respuesta (" + new Date(receipt.submitted_at ? receipt.submitted_at * 1000 : Date.now()).toLocaleString() + "). Si el formulario admite más usos, podés enviar otra." });
          formEl.insertBefore(notice, formEl.firstChild);
        }
      } catch (_error) { /* se ignora */ }
    }
  }

  function applyState(state) {
    if (!state || typeof state !== "object") return;
    currentState = state;
    updateUses(state);
    if (state.available === false) {
      var message = state.status === "cancelled" ? "El formulario fue cancelado." : (state.status === "completed" ? "Ya se recibieron todas las respuestas disponibles." : (formDef.closed_message || "El formulario ya no está disponible."));
      showClosed(message);
    }
  }
  function pollState() {
    if (submitting || !currentState.available) return;
    fetch(endpoints.state, { cache: "no-store" }).then(function (response) {
      if (!response.ok) throw new Error("bad state");
      return response.json();
    }).then(function (state) {
      setConnection(true);
      applyState(state);
    }).catch(function () {
      setConnection(false);
    });
  }
  function startPolling() {
    if (pollTimer) window.clearInterval(pollTimer);
    pollTimer = window.setInterval(pollState, Math.max(2500, pollMs));
    document.addEventListener("visibilitychange", function () { if (!document.hidden) pollState(); });
    window.addEventListener("online", function () { setConnection(true); pollState(); });
    window.addEventListener("offline", function () { setConnection(false); });
  }

  function start() {
    buildForm();
    restoreDraft();
    startPolling();
    if (currentState && currentState.available === false) {
      applyState(currentState);
    }
    var firstFocusable = root.querySelector("input, select, textarea, button");
    if (firstFocusable && !window.matchMedia("(max-width: 640px)").matches) {
      try { firstFocusable.focus({ preventScroll: true }); } catch (_error) { /* noop */ }
    }
  }

  try { ensureClientId(); } catch (_error) { /* se reintenta al enviar */ }
  start();
})();
"""

INIT_JS = r"""
(function () {
  "use strict";
  var statusEl = document.getElementById("telegram-init-status");
  function setStatus(text) {
    if (!statusEl) return;
    statusEl.textContent = text || "";
    statusEl.hidden = !text;
  }
  function readInitData() {
    try {
      var hash = new URLSearchParams((window.location.hash || "").replace(/^#/, ""));
      var data = hash.get("tgWebAppData");
      if (!data) {
        var search = new URLSearchParams(window.location.search || "");
        data = search.get("tgWebAppData");
      }
      if (!data && hash.get("user") && hash.get("auth_date") && hash.get("hash")) {
        data = (window.location.hash || "").replace(/^#/, "");
      }
      return data || "";
    } catch (_error) {
      return "";
    }
  }
  var initData = readInitData();
  if (!initData) return;
  setStatus("Inicializando la mini app desde Telegram…");
  fetch("/api/telegram-init", {
    method: "POST",
    headers: {"Content-Type": "application/json", "Accept": "application/json"},
    body: JSON.stringify({init_data: initData}),
    cache: "no-store",
    credentials: "same-origin"
  }).then(function (response) {
    return response.json().then(function (data) {
      return {ok: response.ok, data: data};
    });
  }).then(function (result) {
    if (result.data && result.data.available) {
      window.location.replace(window.location.pathname + "?verified=1");
      return;
    }
    setStatus(
      (result.data && result.data.message) ||
      "No se pudo inicializar la mini app desde Telegram; ingresá el código de 4 dígitos."
    );
  }).catch(function () {
    setStatus("No se pudo contactar al servidor para inicializar la mini app desde Telegram.");
  });
})();
"""
