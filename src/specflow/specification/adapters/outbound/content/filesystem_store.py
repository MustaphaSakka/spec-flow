from __future__ import annotations

import os
from pathlib import Path

from ....domain.errors import ContentIntegrityError, InvalidValueError


class FileSystemContentStore:
    """Content store adressé par hash sur système de fichiers (dev/test).

    Le content_ref a la forme `sha256/<64 hex>`. Écriture atomique et idempotente.
    """

    def __init__(self, root: str | Path) -> None:
        self._root = Path(root)
        self._root.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _validate_hash(content_hash: str) -> str:
        prefix, sep, hex_part = content_hash.partition(":")
        if (
            sep == ""
            or prefix != "sha256"
            or len(hex_part) != 64
            or any(ch not in "0123456789abcdef" for ch in hex_part)
        ):
            raise InvalidValueError("content_hash must be sha256:<64 lowercase hex>")
        return hex_part

    def _path_for_ref(self, content_ref: str) -> Path:
        parts = content_ref.split("/")
        if len(parts) != 2 or parts[0] != "sha256":
            raise ContentIntegrityError("invalid content_ref")
        hex_part = parts[1]
        if len(hex_part) != 64 or any(ch not in "0123456789abcdef" for ch in hex_part):
            raise ContentIntegrityError("invalid content_ref")
        return self._root / "sha256" / hex_part

    def store(self, content_hash: str, canonical_bytes: bytes) -> str:
        hex_part = self._validate_hash(content_hash)
        directory = self._root / "sha256"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / hex_part
        if path.exists():
            existing = path.read_bytes()
            if existing != canonical_bytes:
                raise ContentIntegrityError("content already exists at hash address with different bytes")
            return f"sha256/{hex_part}"
        temp_path = directory / f".{hex_part}.{os.getpid()}.tmp"
        temp_path.write_bytes(canonical_bytes)
        os.replace(temp_path, path)
        return f"sha256/{hex_part}"

    def load(self, content_ref: str) -> bytes:
        path = self._path_for_ref(content_ref)
        if not path.exists():
            raise FileNotFoundError(content_ref)
        return path.read_bytes()

    def delete(self, content_ref: str) -> None:
        path = self._path_for_ref(content_ref)
        if path.exists():
            path.unlink()

    def list_refs(self) -> list[str]:
        directory = self._root / "sha256"
        if not directory.exists():
            return []
        return [
            f"sha256/{entry.name}"
            for entry in sorted(directory.iterdir())
            if entry.is_file() and not entry.name.startswith(".")
        ]

    def gc_orphans(self, referenced_refs: set[str]) -> int:
        removed = 0
        for content_ref in self.list_refs():
            if content_ref not in referenced_refs:
                self.delete(content_ref)
                removed += 1
        return removed
