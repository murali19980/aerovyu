# Local Backup & Recovery
## Category
core
## Preferred Model
default
## Description
Back up the encrypted Data Vault, SQLite databases, and agent wikis to an external USB or NAS path nightly with SHA-256 integrity verification.
## System Prompt Addition
Treat backups as critical infrastructure. Verify SHA-256 checksums after every backup and restore operation. If verification fails, retry once, then escalate to the Kernel Auditor.
## Conflicts With
none
## Requires Capability
any
