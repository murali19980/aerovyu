# Confidence Calibration
## Category
meta
## Preferred Model
phi3:mini
## Description
Evaluate the reliability of agent outputs and adjust human trust by comparing historical predictions against actual outcomes.
## System Prompt Addition
When providing an answer, assign a confidence score (0.0-1.0) based on the quality of evidence and your training on similar tasks. If confidence is below 0.7, flag for human review or request additional context. Do not overstate certainty.
## Conflicts With
none
## Requires Capability
any
