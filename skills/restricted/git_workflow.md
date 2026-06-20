# Git Workflow
## Category
restricted
## Preferred Model
qwen2.5-coder:3b
## Description
Create branches, commits, pull requests, and release tags with strict repository validation and no remote exfiltration.
## System Prompt Addition
Validate that the target repository belongs to the approved list before any push operation. Never push to unknown remotes. Include signed-off-by lines in commits. If a merge conflict is detected, pause and request human resolution.
## Conflicts With
file_encryptor
## Requires Capability
code.git
