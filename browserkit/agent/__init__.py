"""browserkit Agent Protocol v1。"""
from .act import agent_act
from .candidates import agent_candidates
from .contract import SCHEMA_VERSION
from .observe import agent_observe


async def agent_state(session) -> dict:
    obs = getattr(session, "_agent_last_obs", None)
    return {
        "schema_version": SCHEMA_VERSION,
        "profile": session.profile,
        "session": session.info(),
        "has_observation": bool(obs),
        "last_observation": None if not obs else {
            "snapshot_id": obs.get("snapshot_id"),
            "url": obs.get("url"),
            "title": obs.get("title"),
            "blocked": obs.get("blocked"),
            "elements_count": len(obs.get("elements") or []),
        },
    }


__all__ = ["SCHEMA_VERSION", "agent_observe", "agent_candidates", "agent_act", "agent_state"]