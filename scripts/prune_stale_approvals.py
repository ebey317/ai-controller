"""Clear only old PENDING approvals so a resume cannot resurrect them.

Every Sensei start re-queues up to 50 PENDING entries; a backlog of thousands
of old cloud-send test approvals was coming back on each start. This prunes
just PENDING entries older than the cutoff, keeps every other status and any
malformed line untouched, and writes a timestamped backup before replacing.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

DEFAULT_MAX_AGE_DAYS = 7


def is_stale(entry: dict, now: float, max_age_seconds: float) -> bool:
    if not isinstance(entry, dict) or entry.get("status") != "PENDING":
        return False
    try:
        stamp = float(entry.get("ts", 0))
    except (TypeError, ValueError):
        return False
    return 0 < stamp < now - max_age_seconds


def prune(path, *, now=None, max_age_days=DEFAULT_MAX_AGE_DAYS, apply=False) -> dict:
    target = Path(path)
    reference = float(now if now is not None else time.time())
    cutoff = float(max_age_days) * 86400
    kept, removed, malformed = [], [], []
    for line in target.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except (ValueError, TypeError):
            malformed.append(line)
            kept.append(line)
            continue
        if is_stale(entry, reference, cutoff):
            removed.append(entry)
        else:
            kept.append(line)

    backup = ""
    if apply and removed:
        stamp = datetime.fromtimestamp(reference).strftime("%Y%m%d-%H%M%S")
        backup_path = target.with_name(f"{target.name}.bak-{stamp}")
        shutil.copy2(target, backup_path)
        temporary = target.with_name(f"{target.name}.prune-tmp")
        temporary.write_text("\n".join(kept) + "\n", encoding="utf-8")
        os.replace(temporary, target)
        backup = str(backup_path)

    return {
        "total": len(kept) + len(removed),
        "kept": len(kept),
        "removed": len(removed),
        "malformed_kept": len(malformed),
        "by_type": dict(Counter(str(entry.get("type") or "?") for entry in removed)),
        "backup": backup,
    }
