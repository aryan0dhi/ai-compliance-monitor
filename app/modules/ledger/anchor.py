"""External ledger anchor: the verified chain head, kept outside the database (REQ-06, D-27).

The hash chain alone can't reveal a *consistent* rewrite: someone with write access to the
database can edit entry N and recompute every later hash, or delete entries from the end, and
`verify_chain` still passes. The scheduled check already compares the chain with the head of the
last passing check, but that head is a `ledger_check` row in the same database, so the same
person can rewrite it too.

This module keeps a copy of the last verified head (`seq`, `entry_hash`, when) in a file outside
PostgreSQL (`LEDGER_ANCHOR_PATH`, a separate Docker volume in deploy/gcp/compose.yaml). Every check
compares the chain with it; a passing check moves it forward. Changing entries at or before the
anchored `seq` now also requires write access to that file.

Limits, stated plainly: the file is on the same VM, so it protects against database-only access
(stolen DB credentials, SQL injection), not against full control of the VM. Copying the file
off the machine after each check (docs/operations.md) closes that gap.
"""

import json
import logging
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

logger = logging.getLogger(__name__)

FORMAT = "acm-ledger-anchor-1"


@dataclass(frozen=True)
class Anchor:
    head_seq: int
    head_hash: str
    checked_at: datetime


class AnchorStore(Protocol):
    def read(self) -> Anchor | None:
        """The last anchored head, or None if nothing was anchored yet."""
        ...

    def write(self, anchor: Anchor) -> None:
        """Replace the anchor atomically."""
        ...

    def clear(self) -> None:
        """Forget the anchor (test resets only, which empty the ledger on purpose)."""
        ...


class AnchorUnreadable(RuntimeError):
    """The anchor file exists but can't be parsed: treated as a failed comparison, never as
    'no anchor', so deleting or corrupting the file can't silently disable the check."""


class FileAnchorStore:
    """The anchor as a small JSON file, replaced atomically (write to a temp file, fsync,
    rename), so a crash never leaves half a file."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def read(self) -> Anchor | None:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        try:
            data = json.loads(raw)
            if data.get("format") != FORMAT:
                raise ValueError(f"unknown format {data.get('format')!r}")
            return Anchor(
                head_seq=int(data["head_seq"]),
                head_hash=str(data["head_hash"]),
                checked_at=datetime.fromisoformat(data["checked_at"]),
            )
        except (ValueError, KeyError, TypeError) as exc:
            raise AnchorUnreadable(f"ledger anchor {self.path} is unreadable: {exc}") from exc

    def write(self, anchor: Anchor) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        body = json.dumps(
            {
                "format": FORMAT,
                "head_seq": anchor.head_seq,
                "head_hash": anchor.head_hash,
                "checked_at": anchor.checked_at.isoformat(),
            },
            sort_keys=True,
        )
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".anchor-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(body + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)


def anchor_store_from_settings() -> AnchorStore | None:
    """The configured store, or None when LEDGER_ANCHOR_PATH is unset (external anchoring off)."""
    from app.core.config import get_settings

    path = get_settings().ledger_anchor_path
    return FileAnchorStore(path) if path else None
