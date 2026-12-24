"""Track control identities, never infer the purpose of reordered duplicate captions."""
from __future__ import annotations

from collections import Counter, OrderedDict
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

from .schemas import DesktopAppProfile


def read_profile(directory: Path | None, profile_id: str):
    if not profile_id or Path(profile_id).name != profile_id:
        return None
    directory = directory or Path("packages/twin_sandbox/profiles/desktop")
    for stem in dict.fromkeys((profile_id, profile_id.replace("-", "_"), profile_id.casefold(),
                               profile_id.casefold().replace("-", "_"))):
        path = directory / (stem + ".json")
        if path.is_file():
            profile = DesktopAppProfile.model_validate_json(path.read_text("utf8"))
            if profile.profile_id.casefold().replace("-", "_") == profile_id.casefold().replace("-", "_"):
                return profile
    return None


def changed_duplicates(previous, current, params):
    """Ordinals have meaning only in the same scanned layout and control instance."""
    from .desktop_fields import normalized

    if previous is None:
        return []
    def signature(profile):
        return [(normalized(c.control_name), c.control_type, c.automation_id)
                for c in profile.controls if c.control_type in ("Edit", "ComboBox", "CheckBox")]
    before, after = signature(previous), signature(current)
    if before == after:
        return []
    dup = {name for rows in (before,after)
           for name,n in Counter(row[0] for row in rows).items() if n > 1}
    return list(dict.fromkeys(key.split("#")[0] for key in params
                              if normalized(key.split("#")[0]) in dup))


@dataclass(frozen=True)
class Option:
    key: str
    control_id: str
    kind: str
    value: str


@dataclass(frozen=True)
class Document:
    key: tuple
    number: str
    choices: tuple[Option,...]


# An empty initial selection can be restored only on the exact same live window.
# Keep hashes of last confirmed values in memory only, never persist user inputs.
_records = OrderedDict()
_lock = Lock()


def defaults_for(document, new_number, params):
    if not document or not document.number or not new_number or new_number == document.number:
        return {}
    with _lock:
        last = _records.get(document.key)
    if not last or last[0] != hash(document.number):
        return {}
    resets = {}
    for option in document.choices:
        previous = last[1].get((option.key,option.control_id,option.kind))
        if previous == hash(option.value) and option.key not in params:
            resets[option.key] = "false" if option.kind=="check" else ""
    return resets


def remember(before, after):
    if not before or not after or before.key != after.key or not after.number:
        return
    with _lock:
        old = _records.pop(before.key, None)
        known = set(old[1]) if old and old[0] == hash(before.number) else set()
        for option in before.choices:
            if not before.number and option.value == ("false" if option.kind == "check" else ""):
                known.add((option.key,option.control_id,option.kind))
        saved = {(item.key,item.control_id,item.kind):hash(item.value)
                 for item in after.choices if (item.key,item.control_id,item.kind) in known}
        _records[after.key] = (hash(after.number),saved)
        while len(_records)>128:
            _records.popitem(last=False)
