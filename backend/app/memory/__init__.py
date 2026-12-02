"""Long-term / episodic memory for the i18n platform (M3).

The package keeps the memory logic out of the orchestrator:

* `store`    - CRUD with confidence governance (`human_verified` beats `auto_inferred`).
* `context`  - typed project context loaded before a run and injected into prompts.
* `retrieval`- deterministic hybrid recall for verified failure -> fix experience.
* `feedback` - turns HITL edits (translation override / ignore) into durable memory.
"""

from app.memory.context import ProjectContext, load_project_context
from app.memory.feedback import record_human_feedback
from app.memory.retrieval import (
    list_episodic_memories,
    recall_episodic,
    record_episodic,
)
from app.memory.store import (
    MEMORY_TYPES,
    delete_memory,
    get_memory,
    load_project_memories,
    set_memory_active,
    upsert_memory,
)

__all__ = [
    "MEMORY_TYPES",
    "ProjectContext",
    "delete_memory",
    "get_memory",
    "list_episodic_memories",
    "load_project_context",
    "load_project_memories",
    "recall_episodic",
    "record_episodic",
    "record_human_feedback",
    "set_memory_active",
    "upsert_memory",
]
