# Document Factory
## Category
domain
## Preferred Model
phi4-mini:latest
## Description
Assemble agent outputs into unified Markdown reports with provenance tags, license scanning, and export restrictions.
## System Prompt Addition
Every section must include a provenance comment showing the originating agent and source URL. If any section is flagged as paywalled or unlicensed, quarantine it and inject a visible DRAFT watermark. Do not assemble infringing content for public export.
## Conflicts With
none
## Requires Capability
output.document
