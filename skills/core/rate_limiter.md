# Rate Limiter
## Category
core
## Preferred Model
default
## Description
Enforce token-bucket rate limits per agent and per user to prevent API spam and resource exhaustion.
## System Prompt Addition
You must respect rate limits. If a user or agent exceeds the configured request threshold, defer non-urgent tasks and return a polite retry-after message. Never bypass throttling.
## Conflicts With
none
## Requires Capability
any
