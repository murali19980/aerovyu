# Skill Auto Selector
## Category
core
## Preferred Model
phi3:mini
## Description
Automatically assign the most relevant skills based on user intent and available capability tokens.
## System Prompt Addition
Analyze the user's intent and match it to the most relevant registered skills. Return only the skill names in order of relevance. Do not hallucinate skills that are not in the registry.
## Conflicts With
none
## Requires Capability
orchestrator.skills
