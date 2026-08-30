from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import re
from uuid import uuid4

from .models import AuditEntry, CalSet, utc_now


class CalSetLibrary:
    """Append-only JSON CalSet library.

    Saving the same logical name always creates a new versioned record.  Existing
    files are never selected as write targets.
    """

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def list_calsets(self) -> list[CalSet]:
        if not self.root.exists():
            return []
        records: list[CalSet] = []
        for path in sorted(self.root.glob("*.json")):
            try:
                records.append(CalSet.from_dict(json.loads(path.read_text(encoding="utf-8"))))
            except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
                continue
        return sorted(records, key=lambda item: (item.name.casefold(), item.version, item.created_at))

    def save_new_version(self, calset: CalSet) -> tuple[CalSet, Path]:
        existing = [item for item in self.list_calsets() if item.name.casefold() == calset.name.casefold()]
        version = max((item.version for item in existing), default=0) + 1
        family_id = existing[-1].family_id if existing else calset.family_id
        record_id = str(uuid4())
        stored = replace(
            calset,
            version=version,
            family_id=family_id,
            record_id=record_id,
            created_at=utc_now(),
            audit_log=calset.audit_log + (AuditEntry("saved", f"Stored immutable version {version}"),),
        )
        self.root.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^A-Za-z0-9._-]+", "-", stored.name.strip()).strip("-.") or "calset"
        path = self.root / f"{slug}__v{version:03d}__{record_id[:8]}.json"
        if path.exists():
            raise FileExistsError(f"Refusing to overwrite existing CalSet: {path.name}")
        temp_path = path.with_suffix(".tmp")
        temp_path.write_text(json.dumps(stored.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        temp_path.replace(path)
        return stored, path
