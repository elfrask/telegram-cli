# tgc-tunnel-dsh

Plugin [Cordis](https://github.com/deepseek-ai/deepseek-harness) para
**DeepSeek Harness** que añade `/tgc-tunnel`: espeja la sesión actual en tu chat
de Telegram y deja que le escribas instrucciones desde el móvil.

Lo instala `tgc plug-install tunnel-dsh` (copia este paquete a
`~/.tgc/plugins/tunnel-dsh` y, con `--register`, ejecuta
`dsh plugin --profile <perfil> add <dir>`). No edites los archivos a mano: el
instalador sustituye `__TGC_BIN__` por el ejecutable real de `tgc`.

## Uso

1. Dentro de una sesión de DeepSeek Harness escribe `/tgc-tunnel`.
2. En Telegram aparece `🛰️ Túnel abierto · dsh · sesión …`.
3. Habla desde Telegram (`/tgc-detach`, `/tgc-cancel`, `/tgc-status`).
4. Vuelve a escribir `/tgc-tunnel` (o `/tgc-tunnel off`) para cerrarlo.

Los eventos (mensajes del usuario, streaming del asistente, herramientas y
estado) viajan como NDJSON a `tgc tunnel bridge` por stdio; los prompts que
llegan de Telegram se aplican con `agent.followup(...)`. Todo fallo se registra
en `~/.tgc/logs/tunnel-dsh.log` y **nunca** interrumpe al agente.

## Requisitos

- DeepSeek Harness con registro de comandos y eventos `agent/*` (v0.2+).
- `tgc` vinculado (`tgc set token`, `tgc login`) y el daemon disponible.
- Tras instalar o actualizar el plugin: reinicia/reload el perfil de DSH.
