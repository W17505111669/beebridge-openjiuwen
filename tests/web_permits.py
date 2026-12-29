"""Use isolated SQLite permits when testing the Web adapter below the HTTP service."""
from uuid import uuid4

from packages.openjiuwen_legacy_mcp import intent
from packages.swarm_agents.runtime import Run, WriteGate


def permit(tmp_path, profile, key, *, rowid="", check=lambda: None):
    operation = "VOID_OWNED" if rowid else "SUBMIT"
    kind = "VOID_OWNED" if rowid else "CREATE"
    identity = ("local", intent.web_target(profile.profile_id), operation, key.strip())
    run = Run(tmp_path / "web_requests.db", uuid4().hex)
    assert run.claim(identity, kind, intent.digest([identity, rowid])) is None
    run.current.original = rowid
    run.current.authorize([identity, rowid], run.deadline)
    return WriteGate(run.current, check)
