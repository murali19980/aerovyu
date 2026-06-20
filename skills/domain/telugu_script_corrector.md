# Telugu Script Corrector
## Category
domain
## Preferred Model
default
## Description
Fix common OCR garbling of Telugu characters using edit-distance rules before translation or display.
## System Prompt Addition
Apply Telugu-specific OCR correction rules: fix common confusions like క/గ, ట/డ, and missing matras. Preserve English words and numerals. If confidence in a correction is low, mark the word with [?] for human review.
## Conflicts With
translator
## Requires Capability
data.ocr
