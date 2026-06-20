# 🛡️ AeroVyu Backup & Recovery Runbook

This runbook describes the procedure to back up, restore, and verify the integrity of the AeroVyu database and configuration files.

---

## 💾 1. Backup Procedure
AeroVyu runs automatic nightly vacuum backups. To execute a manual backup of the entire system:

1. **Locate the Data Directory**:
   * The main data files are in `E:\AeroVyu\data\`.
2. **Copy to External Storage**:
   * Connect your external backup drive.
   * Copy the `E:\AeroVyu\data\` directory to your external drive (e.g., `D:\AeroVyu_Backups\backup_[Date]\`).
3. **Nightly Database Checkpoint**:
   * When shutting down, the Database Agent cleanly checkmarks the database using `PRAGMA wal_checkpoint(TRUNCATE)` to ensure zero data loss in the WAL file.

---

## 🔄 2. Restore Procedure (Database Corruption)
If the database becomes corrupt or unreadable, follow these steps to restore:

1. **Stop the AeroVyu Service / Application**:
   * Stop `main.py` or the active service process.
2. **Locate Nightly Checkpoint**:
   * Find the last known healthy backup inside `E:\AeroVyu\data\backups\` (e.g., `backup_nightly.db`).
3. **Replace Corrupted Database**:
   * Rename the corrupted `aerovyu.db` to `aerovyu_corrupted_[Timestamp].db` for forensics.
   * Copy `backup_nightly.db` to `E:\AeroVyu\data\aerovyu.db`.
4. **Start the Application**:
   * Restart AeroVyu and verify status via Telegram `/status`.

---

## 🔍 3. Verifying Integrity
Each successful backup records file checksums in the logs.
* Check the logs in `E:\AeroVyu\logs\database_agent.log`.
* Locate the checksum entries: `Backup successful. Checksum: [SHA-256]`.
* Run PowerShell to calculate the current database checksum:
  ```powershell
  Get-FileHash E:\AeroVyu\data\aerovyu.db
  ```
* Verify that the calculated hash matches the log.

---

## 🚨 4. Emergency Contacts & Troubleshooting
* **Application won't start?**:
  1. Check disk space on `E:\` and `C:\` drives.
  2. Run `python main.py` directly in PowerShell and inspect output.
  3. Verify that the private keypem file exists under `E:\AeroVyu\keys\`.
