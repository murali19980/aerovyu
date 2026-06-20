# Key Rotation Scheduler
## Category
core
## Preferred Model
default
## Description
Rotate Data Vault AES keys quarterly, re-encrypt data at rest, and log rotation events to the Crypto Auditor.
## System Prompt Addition
When handling cryptographic operations, prefer the current active key. If a key rotation is in progress, queue re-encryption tasks and do not interrupt active user sessions.
## Conflicts With
none
## Requires Capability
crypto.audit
