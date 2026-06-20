# AeroVyu Family Data Rules & Privacy Policy

AeroVyu is designed as a **sovereign, local-first multi-agent system** to protect your family's personal documents, health prescription notes, and news preferences. This document outlines in plain language how your data is handled and your privacy rights.

---

## 🔒 1. Safe & Local Storage
- **No Remote Cloud Sharing**: All your documents, audio notes, text transcriptions, and preferences stay on our local machine. We do not sell, leak, or share your data with external cloud providers or tracking algorithms.
- **Strong Encryption**: Any personal files stored in the database or our `data_lake/` folders are heavily encrypted using secure industrial encryption keys (AES-GCM). Even if someone gains physical access to the folder, they cannot read your files.

---

## ⏳ 2. Retention Policies
- **Document Expiration**: By default, scraped items and transcriptions are cataloged. If you request a data purge, we immediately erase all underlying text files from the data lake and permanently wipe the database registry.
- **No Persistent Logs**: We only audit technical connection metrics to maintain uptime. We do not record search history or profile your interests.

---

## 🛠️ 3. Family Privacy Controls
You have full control over your stored data. You can execute these commands directly in your Telegram Chat at any time:

1. **`/mydata` (Check Stored Data)**:
   - Returns a comprehensive summary of all encrypted files and registry records linked to your Telegram User ID.
   - Shows file counts by category (e.g. OCR images, Voice recordings).
   
2. **`/delete` (Permanent Erasure)**:
   - Permanently deletes every single personal file, transcription, and index associated with your User ID.
   - Completely purges files from physical disk folders (`data_lake/`).
   - Wipes all database logs.
   - Sends you a final tally: *"Purge complete. 0 records remaining."*

---

## ⚠️ 4. Cooldown Safety Safeguards
- To prevent spam and resource exhaustion on local drives, the `/delete` command has a mandatory **60-second cooldown** per user.
- If you attempt a purge twice within 60 seconds, the bot will gently prompt you to wait.

*AeroVyu: Designed to keep your family's daily digital life secure, private, and local.*
