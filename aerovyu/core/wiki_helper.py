"""wiki_helper.py – Filesystem markdown wiki utilities with versioned locking.

Phase 13 additions:
  - acquire_wiki_lock / release_wiki_lock: file-existence-based mutual exclusion.
  - append_wiki_entry now writes to provisional.md on lock contention.
  - reconcile_provisional_writes merges provisional entries into wiki.md and
    quarantines conflicts into quarantine.md.
"""

import os
import re
from pathlib import Path
from typing import Dict, List, Any, Optional
from aerovyu.core.config_loader import get_config, PROJECT_ROOT


# ---------------------------------------------------------------------------
# Lock helpers
# ---------------------------------------------------------------------------

def acquire_wiki_lock(agent_id: str) -> bool:
    """Creates a lock file for the agent's wiki directory.

    Returns:
        True if the lock was acquired successfully, False if it already exists.
    """
    wiki_root = PROJECT_ROOT / "wiki"
    agent_wiki_dir = wiki_root / agent_id
    agent_wiki_dir.mkdir(parents=True, exist_ok=True)
    lock_file = agent_wiki_dir / ".lock"
    if lock_file.exists():
        return False
    try:
        lock_file.touch(exist_ok=False)
        return True
    except FileExistsError:
        return False


def release_wiki_lock(agent_id: str) -> None:
    """Removes the lock file for the agent's wiki directory.

    Silently ignores if the lock file does not exist.
    """
    wiki_root = PROJECT_ROOT / "wiki"
    lock_file = wiki_root / agent_id / ".lock"
    try:
        lock_file.unlink()
    except FileNotFoundError:
        pass


# ---------------------------------------------------------------------------
# Append helpers
# ---------------------------------------------------------------------------

def _format_entry_block(entry: Dict[str, Any]) -> str:
    """Formats a wiki entry dict into a markdown block string."""
    correlation_id = entry.get("correlation_id", "unknown")
    timestamp = entry.get("timestamp", "unknown")
    error_type = entry.get("error_type", "unknown")
    context = entry.get("context", "unknown")
    resolution = entry.get("resolution", "unknown")
    validation = entry.get("validation", "Pending manual intervention")
    related_agents = entry.get("related_agents", [])

    block = (
        f"### [ERROR_RESOLVED] Correlation ID: {correlation_id}\n"
        f"- **Timestamp:** {timestamp}\n"
        f"- **Error Type:** {error_type}\n"
        f"- **Context:** {context}\n"
        f"- **Resolution Strategy:** {resolution}\n"
        f"- **Validation:** {validation}\n"
    )
    if related_agents:
        related_str = ", ".join(related_agents) if isinstance(related_agents, list) else str(related_agents)
        block += f"- **Related Agents:** {related_str}\n"
    block += "\n"
    return block


def append_wiki_entry(agent_id: str, entry: Dict[str, Any]) -> None:
    """Appends a resolved error entry to the agent's localized markdown knowledge base.

    If the wiki lock cannot be acquired the entry is written to the dead-letter
    queue (``wiki/{agent_id}/provisional.md``) instead. The caller can later
    merge provisional entries back with :func:`reconcile_provisional_writes`.

    Creates directory and file structure if missing.

    Args:
        agent_id: Identifier of the logging agent.
        entry: Dict containing error details (correlation_id, error_type,
               context, resolution, etc.).
    """
    config = get_config()
    wiki_root = PROJECT_ROOT / "wiki"
    agent_wiki_dir = wiki_root / agent_id
    agent_wiki_dir.mkdir(parents=True, exist_ok=True)
    wiki_file = agent_wiki_dir / "wiki.md"

    # Attempt to acquire the lock
    lock_acquired = acquire_wiki_lock(agent_id)
    if not lock_acquired:
        # Fall back to dead-letter queue (provisional.md)
        provisional_file = agent_wiki_dir / "provisional.md"
        if not provisional_file.exists():
            with open(provisional_file, "w", encoding="utf-8") as f:
                f.write(f"# {agent_id} Provisional Wiki Entries\n\n")
        block = _format_entry_block(entry)
        with open(provisional_file, "a", encoding="utf-8") as f:
            f.write(block)
        return

    try:
        # Initialize file if empty or new
        if not wiki_file.exists():
            with open(wiki_file, "w", encoding="utf-8") as f:
                f.write(f"# {agent_id} Knowledge Wiki\n\n")

        block = _format_entry_block(entry)
        with open(wiki_file, "a", encoding="utf-8") as f:
            f.write(block)
    finally:
        release_wiki_lock(agent_id)


# ---------------------------------------------------------------------------
# Reconciliation
# ---------------------------------------------------------------------------

def reconcile_provisional_writes(agent_id: str) -> Dict[str, int]:
    """Merges provisional.md entries into wiki.md; quarantines conflicts.

    A conflict is defined as: a provisional entry whose ``correlation_id``
    already exists in wiki.md.  Non-conflicting entries are appended to
    wiki.md.  Conflicting entries are appended to quarantine.md.

    After reconciliation provisional.md is cleared.

    Args:
        agent_id: Agent whose provisional entries should be merged.

    Returns:
        Dict with keys ``merged`` and ``quarantined`` counts.
    """
    wiki_root = PROJECT_ROOT / "wiki"
    agent_wiki_dir = wiki_root / agent_id
    provisional_file = agent_wiki_dir / "provisional.md"
    wiki_file = agent_wiki_dir / "wiki.md"
    quarantine_file = agent_wiki_dir / "quarantine.md"

    stats = {"merged": 0, "quarantined": 0}

    if not provisional_file.exists():
        return stats

    # Read existing correlation IDs from wiki.md
    existing_corr_ids: set = set()
    if wiki_file.exists():
        header_pattern = re.compile(r"^###\s+\[ERROR_RESOLVED\]\s+Correlation\s+ID:\s*(.+)$")
        with open(wiki_file, "r", encoding="utf-8") as f:
            for line in f:
                m = header_pattern.match(line.strip())
                if m:
                    existing_corr_ids.add(m.group(1).strip())

    # Parse provisional entries as raw blocks split by the header pattern
    with open(provisional_file, "r", encoding="utf-8") as f:
        raw = f.read()

    header_pattern = re.compile(r"(^### \[ERROR_RESOLVED\].*$)", re.MULTILINE)
    parts = header_pattern.split(raw)

    # parts = [preamble, header0, body0, header1, body1, ...]
    entries_raw: list = []
    i = 1
    while i + 1 < len(parts):
        header = parts[i].strip()
        body = parts[i + 1]
        entries_raw.append(header + "\n" + body)
        i += 2

    if not entries_raw:
        # Nothing to reconcile; just clear the provisional file
        provisional_file.unlink(missing_ok=True)
        return stats

    corr_re = re.compile(r"Correlation\s+ID:\s*(.+)$")

    # Ensure wiki and quarantine files exist
    if not wiki_file.exists():
        agent_wiki_dir.mkdir(parents=True, exist_ok=True)
        with open(wiki_file, "w", encoding="utf-8") as f:
            f.write(f"# {agent_id} Knowledge Wiki\n\n")

    merged_blocks: list = []
    quarantined_blocks: list = []

    for block in entries_raw:
        first_line = block.split("\n")[0]
        m = corr_re.search(first_line)
        corr_id = m.group(1).strip() if m else "unknown"
        # Ensure block ends with newline
        clean_block = block.rstrip() + "\n\n"
        if corr_id in existing_corr_ids:
            quarantined_blocks.append(clean_block)
            stats["quarantined"] += 1
        else:
            merged_blocks.append(clean_block)
            existing_corr_ids.add(corr_id)  # prevent duplicate provisionals
            stats["merged"] += 1

    # Write merged entries to wiki.md (acquire lock)
    if merged_blocks:
        lock_acquired = acquire_wiki_lock(agent_id)
        try:
            with open(wiki_file, "a", encoding="utf-8") as f:
                for block in merged_blocks:
                    f.write(block)
        finally:
            if lock_acquired:
                release_wiki_lock(agent_id)

    # Write quarantined entries
    if quarantined_blocks:
        if not quarantine_file.exists():
            with open(quarantine_file, "w", encoding="utf-8") as f:
                f.write(f"# {agent_id} Quarantined Wiki Entries\n\n")
        with open(quarantine_file, "a", encoding="utf-8") as f:
            for block in quarantined_blocks:
                f.write(block)

    # Clear provisional file
    provisional_file.unlink(missing_ok=True)
    return stats


# ---------------------------------------------------------------------------
# Parse helpers (unchanged)
# ---------------------------------------------------------------------------

def parse_all_wikis(agent_ids: List[str]) -> Dict[str, List[Dict[str, Any]]]:
    """Parses knowledge wiki files across agent directories and aggregates them.

    Returns:
        Dict mapping lowercase, normalized error_type -> list of error entries.
    """
    wiki_root = PROJECT_ROOT / "wiki"
    aggregated: Dict[str, List[Dict[str, Any]]] = {}

    header_pattern = re.compile(r"^###\s+\[ERROR_RESOLVED\]\s+Correlation\s+ID:\s*(.+)$")
    field_pattern = re.compile(r"^\s*-\s*\*\*([^*]+):\*\*\s*(.+)$")

    for agent_id in agent_ids:
        wiki_file = wiki_root / agent_id / "wiki.md"
        if not wiki_file.exists():
            continue

        with open(wiki_file, "r", encoding="utf-8") as f:
            current_entry: Optional[Dict[str, Any]] = None

            for line in f:
                line = line.strip()
                if not line:
                    continue

                header_match = header_pattern.match(line)
                if header_match:
                    # Save current entry if finished
                    if current_entry and "error_type" in current_entry:
                        err_key = current_entry["error_type"].lower().strip()
                        aggregated.setdefault(err_key, []).append(current_entry)

                    # Start new entry
                    correlation_id = header_match.group(1).strip()
                    current_entry = {
                        "agent_id": agent_id,
                        "correlation_id": correlation_id,
                        "validation": "Pending manual intervention",  # Default fallback
                    }
                    continue

                if current_entry is not None:
                    field_match = field_pattern.match(line)
                    if field_match:
                        field_name = field_match.group(1).strip()
                        field_val = field_match.group(2).strip()

                        # Normalize keys to match schema
                        if field_name == "Timestamp":
                            current_entry["timestamp"] = field_val
                        elif field_name == "Error Type":
                            current_entry["error_type"] = field_val
                        elif field_name == "Context":
                            current_entry["context"] = field_val
                        elif field_name == "Resolution Strategy":
                            current_entry["resolution"] = field_val
                        elif field_name == "Validation":
                            current_entry["validation"] = field_val
                        elif field_name == "Related Agents":
                            current_entry["related_agents"] = [a.strip() for a in field_val.split(",") if a.strip()]

            # Save trailing entry after EOF
            if current_entry and "error_type" in current_entry:
                err_key = current_entry["error_type"].lower().strip()
                aggregated.setdefault(err_key, []).append(current_entry)

    return aggregated
