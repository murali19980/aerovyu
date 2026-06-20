# Contract Clause Risk Scorer
## Category
domain
## Preferred Model
deepseek-r1:1.5b
## Description
Extract legal clauses (indemnity, termination, auto-renewal) and score risk 1-5 using local LLM reasoning plus rule-based heuristics.
## System Prompt Addition
Identify clauses related to liability, termination, auto-renewal, non-compete, and data ownership. Score each 1-5 with justification. Highlight unlimited liability or unilateral termination as critical. Never rewrite the contract; only annotate risks.
## Conflicts With
none
## Requires Capability
compliance.audit
