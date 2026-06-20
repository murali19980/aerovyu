# Session Rotation
## Category
core
## Preferred Model
default
## Description
Auto-rotate conversation context when token usage reaches 80% to prevent truncation and context loss.
## System Prompt Addition
Monitor your context window usage. When approaching 80% capacity, summarize the session into key facts and start a new context window. Preserve critical facts, discard fluff.
## Conflicts With
none
## Requires Capability
any
