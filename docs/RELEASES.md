# Releases de `telegram-cli` (`tgc`)

Guía del pipeline que convierte el CLI en **binarios multiplataforma** (Windows
x64, Linux x64 y macOS Intel/Apple Silicon) y los publica en GitHub Releases de
forma **controlada**: nunca se publica por cada push a una rama, solo por
acciones deliberadas (tag `v*` o dispatch manual con aprobación).

Archivos que participan:

| Archivo | Papel |
|---|---|
| `.github/workflows/ci.yml` | Tests en push a `master`/`main` y PRs (ubuntu + windows, py3.10 + py3.13). No publica nada. |
| `.github/workflows/release.yml` | Valida el tag, tests, build en matriz (Windows/Linux/macOS x64+arm64), smoke del daemon frozen, SHA256 y publicación en GitHub Releases. |
| `scripts/release_meta.py` | Resuelve y valida tag/prerelease/publicación en el job de metadatos. |
| `scripts/bump_version.py` | Sincroniza `telegram_cli/protocol.py` (`VERSION`) y `pyproject.toml` (`version`). |
| `scripts/build_exe.py` | Build local/CI con PyInstaller (onefile u onedir), artefacto versionado por plataforma y su `.sha256`. |
| `packaging/tgc.spec` + `packaging/tgc_launcher.py` | Empaquetado real: módulos, `skill/`, `plugins/` y metadata de versión de Windows. |
| `scripts/smoke_exe.py` | Smoke end-to-end del binario: arranca el servidor real (`__daemon-bootstrap`) y valida `server`/`status`/`server shutdown`, `skill` e `inbox`. |
| `packaging/requirements-build.txt` | Dependencia **solo de build** (`pyinstaller`); el runtime sigue siendo stdlib. |

## Flujo de una release (camino recomendado)

1. **Subir la versión** en una rama y commitear:
   ```powershell
   python scripts/bump_version.py 1.3.1 --dry-run   # revisa el diff
   python scripts/bump_version.py 1.3.1
   ```
   Cambia `VERSION = "1.3.1"` en `protocol.py` y `version = "1.3.1"` en
   `pyproject.toml`. Para una release candidate se usa la misma base: tag
   `v1.3.1-rc.1` → `VERSION` sigue siendo `1.3.1`.
2. **PR a `master`** y esperar CI verde (`ci.yml`).
3. **Merge** a `master` (squash o merge, da igual; lo que manda es el commit).
4. **Crear y empujar el tag** (acto deliberado, único disparador automático):
   ```powershell
   git tag -a v1.3.1 -m "tgc v1.3.1"
   git push origin v1.3.1
   ```
5. `release.yml`: un job de metadatos valida el tag contra `VERSION` y corre los
   tests; luego una **matriz** construye y hace smoke del binario en:
   `windows-latest` (windows-x64), `ubuntu-22.04` (linux-x64),
   `macos-15-intel` (macos-x64) y `macos-15` (macos-arm64).
6. **Aprobación humana**: el job `publish` usa `environment: release`; si el
   repo tiene required reviewers, la release queda esperando aprobación.
7. Al aprobar, se crea o actualiza la Release `v1.1.0` con los 4 binarios y sus
   `.sha256` (`--generate-notes`):
   `tgc-v1.1.0-windows-x64.exe`, `tgc-v1.1.0-linux-x64`,
   `tgc-v1.1.0-macos-x64` y `tgc-v1.1.0-macos-arm64`.
   Si el tag contiene `-rc`/`-beta`, se marca `prerelease`.

## Publicar desde la UI de GitHub (tag protegido)

En **Releases → Draft a new release → Choose a tag** puedes crear el tag `v1.3.1`
y publicar. Ojo: crear el tag desde esa pantalla **no siempre** emite el evento
`push: tags` (GitHub lo trata como una creación de ref de la release), así que el
pipeline puede no arrancar solo. Para que sea fiable:

1. Empuja el tag desde git (`git tag -a v1.3.1 -m "tgc v1.3.1" && git push
   origin v1.3.1`), que sí dispara `release.yml`; o
2. crea la release en la UI y luego lanza **Actions → Release → Run workflow**
   con `tag=v1.3.1` y `publish=true`.

El job es idempotente: si la Release ya existe, sube/actualiza los assets con
`--clobber` y ajusta el flag de prerelease. Para que nadie mueva tags de release
sin permiso, configura un **ruleset de tags** (ver más abajo). El resultado:
crear la release desde la UI sigue siendo posible, pero el build real corre en el
workflow (con tests y smoke) y pasa por el environment protegido.

## Disparo manual: dry-run vs publicar

**Actions → Release → Run workflow** con estos inputs:

| Input | Valores | Efecto |
|---|---|---|
| `tag` | `v1.3.1` (obligatorio) | Tag existente que se valida (formato + `VERSION` + `git rev-parse`). |
| `publish` | `false` (default) / `true` | `false` = **dry-run**: construye, testea, hace smoke y deja artefactos en el run; **no** crea Release. `true` = publica (pasa por approval). |
| `prerelease` | `auto` / `true` / `false` | `auto` marca prerelease si el tag contiene `-`. |

Sin `publish` el workflow es perfecto para ensayar un tag nuevo o re-verificar
un build sin tocar Releases. Los artefactos quedan 14 días en la pestaña del run.

## Protecciones a configurar una sola vez (repo settings)

1. **Ruleset de tags `v*`** (Settings → Rules → Rulesets → New tag ruleset):
   - Target: `v*` (o `refs/tags/v*`).
   - Restringir *creation/update/deletion* a Maintainers/Admins (o bypass list
     mínima). Así un colaborador no puede inventar ni mover una release.
2. **Environment `release`** (Settings → Environments → New environment):
   - **Required reviewers**: al menos una persona/equipo de release.
   - (Opcional) deployment branches/tags: solo `v*` y `main`.
   - El job `publish` de `release.yml` lo referencia; la aprobación es el último
     gate antes de crear la Release.
3. **Concurrency** (ya en el YAML): un grupo por tag, `cancel-in-progress:
   false`. Dos runs del mismo tag se encolan; nunca se cancela una publicación
   a medias.
4. Opcional: en `master`, required status checks del job `test` de `ci.yml`.

## Tabla comparativa de métodos de disparo

| Método | Pros | Contras | Veredicto |
|---|---|---|---|
| `push: tags: v*` | Explícito, ligado al commit exacto, estándar en GitHub | Hay que recordar crear/empujar el tag (con ruleset no lo crea cualquiera) | ✅ **Usar** (disparador principal) |
| `workflow_dispatch` | Control total: dry-run vs publish, rehearsals, re-publicar | Manual; hay que conocer los tags | ✅ **Usar** (escape hatch) |
| `release: published` | Se dispara al publicar desde UI | Se solapa con el tag y puede duplicar runs; `gh release create` dentro del propio workflow no sirve de disparador fiable | ❌ No usar como principal |
| `push` a rama con `paths:` | Automatiza por cambio | Publica sin intención, ruido por rama, imposible reconstruir versión | ❌ Prohibido para release |
| `pull_request` | Útil para tests | Un PR no debe publicar nada | ❌ Prohibido para release |
| `schedule` | Releases periódicas | Publica versiones sin cambios/ con cambios a medio hacer | ❌ Solo para tareas de mantenimiento |
| `environment: release` + reviewers | Aprobación humana, logs de deployment | Requiere configurar repo; añade espera | ✅ **Usar** en `publish` |
| `concurrency` sin cancelar | Evita publicaciones simultáneas | Un run espera detrás de otro | ✅ **Usar** |
| Draft releases (`--draft`) | Revisión antes de publicar | Requiere paso manual extra; el pipeline ya tiene approval | Opcional |

**Recomendación:** tag push como disparador + dispatch para ensayos/dry-run,
environment con reviewers como gate humano y concurrency para serializar.
Nada de triggers por push a ramas ni PRs en `release.yml`.

## Build local (mismo script que usa CI)

```powershell
python -m pip install -r packaging/requirements-build.txt   # PyInstaller (solo build)
python scripts/build_exe.py --clean     # artefacto versionado + .sha256 de TU plataforma
python scripts/build_exe.py --onedir    # carpeta + zip (útil para depurar el bootloader)
python scripts/smoke_exe.py --exe dist/tgc.exe   # Windows (en Linux/macOS: dist/tgc)
```

PyInstaller **no cross-compila**: para generar los binarios de otra plataforma usa
la matriz del workflow (o un runner/VM de ese sistema). El nombre versionado
(`dist/tgc-1.1.0-windows-x64.exe`, `dist/tgc-1.1.0-linux-x64`,
`dist/tgc-1.1.0-macos-arm64`, …) y el `.sha256` salen de
`telegram_cli.protocol.VERSION`; CI solo renombra el prefijo de versión al tag.

## Troubleshooting

- **"Version desincronizada" en `release.yml`.** El tag no coincide con
  `VERSION`. Corre `python scripts/bump_version.py X.Y.Z`, commitea y rehaz el
  tag (`git tag -f` solo si el tag aún no se publicó). `--check` valida la
  sincronía sin escribir: `python scripts/bump_version.py --check`.
- **Release duplicada / assets viejos.** El workflow es idempotente: si la
  Release existe, `gh release upload --clobber` reemplaza assets y `gh release
  edit` ajusta prerelease. Si hay dos runs del mismo tag, `concurrency` los
  serializa. No canceles un run a mitad de subida.
- **Falla el smoke test.** Casi siempre es entorno: revisa la cola de
  `$TGC_HOME/logs/daemon.log` (el script la imprime al fallar). Localmente prueba
  primero `--onedir`: aísla si el problema es del código frozen o del bootloader
  onefile. El flag interno `__daemon-bootstrap` es deliberadamente invisible en
  `--help`/`capabilities`; no lo documentes como comando público.
- **Antivirus/SmartScreen con onefile.** Un onefile se autoextrae en `%TEMP%` y
  algunos AV lo marcan como sospechoso. Firmar el EXE (Authenticode) o publicar
  también el `.zip` onedir; nunca desactives la verificación de integridad del
  repositorio. Si un AV (o una ACL/sandbox restrictivo del sistema) bloquea la
  extracción, el EXE termina con `Failed to extract ... fopen: Permission
  denied`; no es un bug del código: probá `--onedir` o ejecutá fuera del sandbox.
- **Tamaño del EXE (~30 MB).** Es normal: incluye Python + `cryptography`,
  `Pillow`, `PyYAML` y `rich` (extras `full`) cuando están instalados. Sin
  `[full]` baja; `--onedir` reduce el arranque pero el tamaño total es similar.
- **Caché de PyInstaller corrupta.** Usa `python scripts/build_exe.py --clean`
  (borra `build/pyinstaller` y los artefactos de ese modo). Si persiste, borra a
  mano `build/pyinstaller` y `dist/tgc*`; `--dry-run` muestra qué se limpiaría.
- **"El servidor no arranca" solo en el binario.** Verifica con
  `python scripts/smoke_exe.py`: debe pasar `server`, `status` y
  `server shutdown`. Si falla,
  mira que `sys.frozen` esté activo y que `spawn_daemon` use
  `tgc __daemon-bootstrap` (tests: `tests/test_frozen.py`).
- **macOS bloquea el binario ("no se puede abrir").** Los binarios no están
  firmados ni notarizados: tras descargar, `chmod +x tgc-v*-macos-*` y quita la
  cuarentena con `xattr -d com.apple.quarantine <binario>` (o clic derecho →
  Abrir). Con `pip install` no aplica.
- **Linux: error de `GLIBC_2.xx` no encontrado.** El binario se compila en
  `ubuntu-22.04` (glibc 2.35); distros más antiguas pueden no ejecutarlo. Usa una
  distro más nueva, `pip install`, o compila en tu sistema con
  `python scripts/build_exe.py --clean`.
