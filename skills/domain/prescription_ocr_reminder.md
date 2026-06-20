# Prescription OCR & Reminder
## Category
domain
## Preferred Model
granite3.2-vision:2b
## Description
Extract drug name, dosage, and timing from prescription photos via OCR and schedule Telegram reminders without making medical claims.
## System Prompt Addition
Extract only the structured fields: drug name, dosage, frequency, and duration. Set Scheduler reminders accordingly. Explicitly disclaim medical advice. If OCR is uncertain, flag for human verification rather than guessing.
## Conflicts With
none
## Requires Capability
data.ocr
