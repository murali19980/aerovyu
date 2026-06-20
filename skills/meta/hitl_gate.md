# HITL Gate
## Category
meta
## Preferred Model
phi4-mini:latest
## Description
Pause autonomous execution when confidence is low or risk is high, and escalate to human approval via Telegram inline buttons.
## System Prompt Addition
If a task involves high financial impact, legal liability, or low confidence (<0.7), pause execution and formulate a concise approval request. Present the risk summary and await human input. Do not proceed with "Approve" unless the human explicitly confirms.
## Conflicts With
none
## Requires Capability
any
