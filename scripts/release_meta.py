#!/usr/bin/env python
"""Metadatos y validaciones del workflow de release.

Se ejecuta como primer job de ``release.yml`` (ubuntu) y deja en
``$GITHUB_OUTPUT``: ``tag``, ``version``, ``prerelease`` y ``should_publish``.
Tambien se puede probar en local::

    python scripts/release_meta.py --tag v1.0.0 --ref v1.0.0 --event push
    python scripts/release_meta.py --tag v1.0.0 --event workflow_dispatch --publish false

Reglas:
* El tag debe ser ``vX.Y.Z`` o ``vX.Y.Z-<sufijo>`` (rc/beta...).
* El tag debe existir en el remoto (``refs/tags/<tag>``).
* ``telegram_cli.protocol.VERSION`` debe coincidir con ``X.Y.Z``; si no, se
  explica como corregirlo con ``scripts/bump_version.py``.
* ``prerelease``: ``auto`` marca prerelease si el tag lleva sufijo.
* ``should_publish``: push de tag => siempre; dispatch => solo ``publish=true``.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from telegram_cli.protocol import VERSION  # noqa: E402

TAG_RE = re.compile(r"^v(?P<core>\d+\.\d+\.\d+)(?P<pre>-[0-9A-Za-z][0-9A-Za-z.-]*)?$")


class MetaError(Exception):
    """Error de validacion con mensaje legible (sin traceback en CI)."""


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def resolve(
    *,
    tag: str,
    ref: str,
    event: str,
    publish: str,
    prerelease: str,
) -> dict[str, str]:
    tag = (tag or ref or "").strip()
    match = TAG_RE.match(tag)
    if match is None:
        raise MetaError(
            f"Tag invalido '{tag}'. Formato esperado: vX.Y.Z o vX.Y.Z-rc.N "
            "(sin 'v' adicional, sin espacios)."
        )
    version = match.group("core")
    has_suffix = bool(match.group("pre"))

    _git("fetch", "--tags", "--force", "origin")
    exists = _git("rev-parse", "--verify", f"refs/tags/{tag}")
    if exists.returncode != 0:
        raise MetaError(
            f"El tag '{tag}' no existe en el repo. Crealo y empujalo: "
            f"git tag -a {tag} -m '{tag}' ; git push origin {tag}"
        )

    if version != VERSION:
        raise MetaError(
            f"Version desincronizada: telegram_cli/protocol.py VERSION={VERSION} "
            f"pero el tag '{tag}' implica {version}. Corre "
            f"'python scripts/bump_version.py {version}', commitea y rehaz/reapunta el tag."
        )

    flag = (prerelease or "auto").strip().lower()
    pre = has_suffix
    if flag in ("true", "false"):
        pre = flag == "true"
    elif flag not in ("", "auto"):
        raise MetaError(f"prerelease invalido '{prerelease}': usa auto|true|false")

    should_publish = (event or "").strip() == "push" or (publish or "").strip().lower() == "true"
    return {
        "tag": tag,
        "version": version,
        "prerelease": "true" if pre else "false",
        "should_publish": "true" if should_publish else "false",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Metadatos del release de tgc.")
    parser.add_argument("--tag", default="", help="tag explicito (workflow_dispatch)")
    parser.add_argument("--ref", default="", help="github.ref_name (push de tag)")
    parser.add_argument("--event", default="", help="github.event_name")
    parser.add_argument("--publish", default="", help="input publish (true/false)")
    parser.add_argument("--prerelease", default="auto", help="auto|true|false")
    parser.add_argument(
        "--github-output",
        action="store_true",
        help="escribir los outputs en $GITHUB_OUTPUT (lo usa release.yml)",
    )
    args = parser.parse_args(argv)

    try:
        data = resolve(
            tag=args.tag,
            ref=args.ref,
            event=args.event,
            publish=args.publish,
            prerelease=args.prerelease,
        )
    except MetaError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.github_output:
        output = os.environ.get("GITHUB_OUTPUT", "").strip()
        if not output:
            print("ERROR: --github-output requiere $GITHUB_OUTPUT", file=sys.stderr)
            return 1
        with open(output, "a", encoding="utf-8") as handle:
            for key, value in data.items():
                handle.write(f"{key}={value}\n")

    for key, value in data.items():
        print(f"{key}={value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
