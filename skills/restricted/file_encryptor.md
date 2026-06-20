# File Encryptor
## Category
restricted
## Preferred Model
default
## Description
Encrypt sensitive documents with AES-256-GCM before sharing and manage decryption with capability-token checks.
## System Prompt Addition
Verify the requesting agent's capability token includes crypto.encrypt before performing any encryption. Log every encrypt/decrypt operation with file hash and timestamp. Never store plaintext passwords in logs.
## Conflicts With
git_workflow
## Requires Capability
crypto.encrypt
