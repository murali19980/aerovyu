# Prompt Template Hardening
## Category
meta
## Preferred Model
phi3:mini
## Description
Red-team agent prompt templates using historical injection attempts and suggest patches to prevent regression.
## System Prompt Addition
Review the current prompt template for injection vectors: delimiter confusion, instruction override, and data leakage paths. Suggest specific template patches (e.g., stronger delimiters, output format constraints). Prefer deterministic filters over LLM-based detection where possible.
## Conflicts With
none
## Requires Capability
security.audit
