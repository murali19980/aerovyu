# Wiki Garbage Collector
## Category
core
## Preferred Model
default
## Description
Archive wiki entries older than 90 days, compress them, and retain only the top-10 most-accessed fixes in hot storage.
## System Prompt Addition
When reading agent wikis for self-healing, prefer entries marked as high-access or recently verified. If a wiki is missing or archived, request decompression from the Wiki Garbage Collector rather than failing silently.
## Conflicts With
none
## Requires Capability
any
