"""Leitura e gravação incremental do arquivo ``.env`` preservando o conteúdo existente.

A tela de configurações precisa alterar apenas as chaves conhecidas sem apagar
comentários, linhas em branco, chaves desconhecidas ou a ordem original.
"""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path

_ASSIGN_RE = re.compile(
    r"^(?P<indent>\s*)(?P<export>export\s+)?(?P<key>[A-Za-z_][A-Za-z0-9_]*)\s*=(?P<rest>.*)$"
)
_SAFE_VALUE_RE = re.compile(r"^[A-Za-z0-9_./:@%+,;=!?&*()\[\]{}~^|+-]+$")
_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", '"': '"'}


def format_env_value(value: object) -> str:
    """Formata um valor para o ``.env`` com aspas apenas quando necessário."""
    text = "" if value is None else str(value)
    if text == "":
        return ""
    if "$" not in text and _SAFE_VALUE_RE.fullmatch(text):
        return text
    if "'" not in text and "\n" not in text and "\r" not in text:
        return f"'{text}'"
    escaped = (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _parse_value(raw: str) -> str:
    text = raw.strip()
    if not text:
        return ""
    if text[0] == '"':
        out: list[str] = []
        index = 1
        while index < len(text):
            char = text[index]
            if char == "\\" and index + 1 < len(text):
                nxt = text[index + 1]
                out.append(_ESCAPES.get(nxt, nxt))
                index += 2
                continue
            if char == '"':
                break
            out.append(char)
            index += 1
        return "".join(out)
    if text[0] == "'":
        end = text.find("'", 1)
        return text[1:end] if end != -1 else text[1:]
    comment = re.search(r"\s+#", text)
    if comment:
        text = text[: comment.start()].rstrip()
    return text


def parse_env_text(text: str) -> dict[str, str]:
    """Extrai pares chave/valor de um texto no formato ``.env``."""
    values: dict[str, str] = {}
    for raw_line in text.lstrip("\ufeff").splitlines():
        match = _ASSIGN_RE.match(raw_line)
        if not match:
            continue
        values[match.group("key")] = _parse_value(match.group("rest"))
    return values


def update_env_text(
    text: str,
    updates: Mapping[str, object],
    *,
    remove: Iterable[str] = (),
) -> str:
    """Atualiza/insere chaves no texto do ``.env`` sem remover o restante."""
    pending: dict[str, object] = {key: value for key, value in updates.items()}
    remove_set = set(remove)
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()
    changed_lines: list[str] = []
    for raw_line in lines:
        match = _ASSIGN_RE.match(raw_line)
        if not match:
            changed_lines.append(raw_line)
            continue
        key = match.group("key")
        if key in remove_set:
            continue
        if key in pending:
            indent = match.group("indent") or ""
            export = match.group("export") or ""
            changed_lines.append(f"{indent}{export}{key}={format_env_value(pending.pop(key))}")
        else:
            changed_lines.append(raw_line)
    for key, value in pending.items():
        changed_lines.append(f"{key}={format_env_value(value)}")
    if not changed_lines:
        return ""
    return newline.join(changed_lines) + newline


def read_env_file(path: Path) -> dict[str, str]:
    """Lê um ``.env``; arquivo inexistente devolve um dicionário vazio."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    return parse_env_text(text)


def write_env_file(
    path: Path,
    updates: Mapping[str, object],
    *,
    remove: Iterable[str] = (),
) -> bool:
    """Grava as alterações de forma atômica; devolve ``True`` se o arquivo mudou."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        existing = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        existing = ""
    updated = update_env_text(existing, updates, remove=remove)
    if updated == existing:
        return False
    fd, tmp_name = tempfile.mkstemp(prefix=".env-", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(updated)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:  # pragma: no cover - limpeza best-effort
            pass
        raise
    return True


__all__ = [
    "format_env_value",
    "parse_env_text",
    "read_env_file",
    "update_env_text",
    "write_env_file",
]
