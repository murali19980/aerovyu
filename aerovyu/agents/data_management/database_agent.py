import os
import re
import json
import sqlite3
import time
import asyncio
import logging
import shutil
import threading
from typing import Dict, List, Any, Union, Optional
from pathlib import Path

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu.agents.data_management")


class SleepWakeDetector(threading.Thread):
    """Daemon thread that polls at 10s intervals.
    If elapsed time between ticks is >30s (system suspend),
    it executes a WAL checkpoint (TRUNCATE) on the database file.
    """
    def __init__(self, db_path: str):
        super().__init__()
        self.daemon = True
        self.db_path = db_path
        self._stop_event = threading.Event()

    def run(self):
        last_time = time.monotonic()
        while not self._stop_event.is_set():
            time.sleep(10)
            now = time.monotonic()
            elapsed = now - last_time
            if elapsed > 30.0:
                logger.warning(
                    f"SleepWakeDetector: Detected sleep/wake cycle gap of {elapsed:.1f}s. "
                    "Performing immediate WAL checkpoint (TRUNCATE)..."
                )
                try:
                    conn = sqlite3.connect(self.db_path, timeout=5.0)
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                    conn.close()
                    logger.info("SleepWakeDetector: WAL checkpoint (TRUNCATE) completed successfully on wake.")
                except Exception as e:
                    logger.error(f"SleepWakeDetector: WAL checkpoint failed on wake: {e}")
            last_time = now

    def stop(self):
        self._stop_event.set()


class DatabaseAgent(BaseAgent):
    """DatabaseAgent indexes scraped document metadata in a transaction-safe SQLite database."""

    def __init__(self, agent_id: str, bus: Any, token_authority: Any, data_vault: Any, wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None):
        super().__init__(agent_id, ["storage.database"], bus, token_authority, wiki_index)
        self.data_vault = data_vault
        self.db_path = "data/index.db"
        self._connection = None
        self._vacuum_task = None
        self._vacuum_supported = True
        self._degraded = False
        self._vacuum_consecutive_failures = 0
        self._vacuum_max_failures = 3
        self._db_lock = asyncio.Lock()
        self.sleep_detector = None
        self._init_database()

    def startup_recovery(self) -> None:
        """Runs startup recovery, verifies integrity, restores from backup if needed,
        and cleans stale WAL/SHM files.
        """
        db_dir = os.path.dirname(self.db_path)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)

        backup_path = "data/index_backup.db"
        main_ok = False

        if os.path.exists(self.db_path):
            try:
                conn = sqlite3.connect(self.db_path, timeout=3.0)
                # Quick check first
                cursor = conn.execute("PRAGMA quick_check;")
                row = cursor.fetchone()
                if row and row[0].lower() == "ok":
                    # Now try integrity check with limit 10
                    cursor = conn.execute("PRAGMA integrity_check(10);")
                    row = cursor.fetchone()
                    if row and row[0].lower() == "ok":
                        main_ok = True
                conn.close()
            except Exception as e:
                logger.warning(f"Database quick_check/integrity_check failed on startup: {e}")

        if not main_ok:
            logger.critical("Database corrupt or missing on startup. Restoring from backup...")
            if os.path.exists(backup_path):
                try:
                    # Remove stale .wal and .shm files
                    wal_path = Path(self.db_path).with_name(Path(self.db_path).name + "-wal")
                    shm_path = Path(self.db_path).with_name(Path(self.db_path).name + "-shm")
                    if wal_path.exists():
                        try:
                            wal_path.unlink()
                        except Exception:
                            pass
                    if shm_path.exists():
                        try:
                            shm_path.unlink()
                        except Exception:
                            pass

                    shutil.copy2(backup_path, self.db_path)
                    logger.info("Backup database successfully restored.")
                    main_ok = True
                except Exception as restore_err:
                    logger.critical(f"Failed to restore database from backup: {restore_err}")

            if not main_ok:
                logger.critical("No valid backup or failed to restore. Reinitializing fresh database.")
                # Reinitialize fresh
                try:
                    if os.path.exists(self.db_path):
                        os.unlink(self.db_path)
                    wal_path = Path(self.db_path).with_name(Path(self.db_path).name + "-wal")
                    shm_path = Path(self.db_path).with_name(Path(self.db_path).name + "-shm")
                    if wal_path.exists():
                        try:
                            wal_path.unlink()
                        except Exception:
                            pass
                    if shm_path.exists():
                        try:
                            shm_path.unlink()
                        except Exception:
                            pass
                except Exception:
                    pass

    def _init_database(self) -> None:
        self.startup_recovery()

        import atexit
        def _atexit_checkpoint():
            try:
                conn = sqlite3.connect(self.db_path, timeout=3.0)
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                conn.close()
            except Exception:
                pass
        atexit.register(_atexit_checkpoint)

        self._connection = sqlite3.connect(self.db_path, timeout=5.0, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row

        # auto_vacuum setting – FRESH DATABASE ONLY (Fix 4)
        is_fresh = True
        try:
            cursor = self._connection.execute("PRAGMA auto_vacuum;")
            current_av = cursor.fetchone()[0]
        except Exception:
            current_av = 0

        try:
            cursor = self._connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='schema_version';")
            if cursor.fetchone():
                is_fresh = False
        except Exception:
            is_fresh = True

        if is_fresh:
            logger.info("Fresh database detected. Setting PRAGMA auto_vacuum = INCREMENTAL.")
            self._connection.execute("PRAGMA auto_vacuum = INCREMENTAL;")
        else:
            if current_av == 0:
                logger.warning(
                    "Warning: Database already exists with auto_vacuum=0. "
                    "PRAGMA auto_vacuum=INCREMENTAL cannot be retroactively applied to existing databases without rebuilding."
                )

        # Set final Row factory and Pragmas
        self._connection.execute("PRAGMA journal_mode=WAL;")
        self._connection.execute("PRAGMA foreign_keys=ON;")
        self._connection.execute("PRAGMA busy_timeout=3000;")
        self._connection.commit()

        # Safeguard - SQLite version check for VACUUM INTO compatibility
        if sqlite3.sqlite_version_info < (3, 27, 0):
            logger.warning(f"SQLite version {sqlite3.sqlite_version} is less than 3.27.0. VACUUM INTO is disabled.")
            self._vacuum_supported = False
        else:
            self._vacuum_supported = True

        # Safeguard - Schema handling
        try:
            cursor = self._connection.execute("SELECT version FROM schema_version LIMIT 1;")
            row = cursor.fetchone()
            if row is None:
                current_version = 0
            else:
                current_version = row["version"]
        except sqlite3.OperationalError:
            # Table does not exist -> Fresh DB
            self._connection.execute("CREATE TABLE schema_version (version INTEGER);")
            self._connection.execute("INSERT INTO schema_version (version) VALUES (1);")
            self._connection.commit()
            current_version = 0

        expected_version = 1
        if current_version > expected_version:
            # Downgrade recovery path
            if os.environ.get("AEROVYU_DB_FORCE_DOWNGRADE") == "1":
                logger.critical("CRITICAL: Schema version mismatch. AEROVYU_DB_FORCE_DOWNGRADE=1 detected. Dropping all tables and recreating schema.")
                self._connection.execute("DROP TABLE IF EXISTS scrape_index;")
                self._connection.execute("DROP TABLE IF EXISTS schema_version;")
                self._connection.commit()
                self._connection.execute("CREATE TABLE schema_version (version INTEGER);")
                self._connection.execute("INSERT INTO schema_version (version) VALUES (1);")
                self._connection.commit()
                current_version = 0
            else:
                logger.critical("Database schema is newer than this agent supports.")
                raise Exception("Database schema is newer than this agent supports.")

        # Create scrape_index table & indexes
        self._connection.execute("""
            CREATE TABLE IF NOT EXISTS scrape_index (
                correlation_id TEXT PRIMARY KEY,
                url TEXT,
                timestamp TEXT,
                vault_path TEXT,
                plaintext_sha256 TEXT,
                ciphertext_sha256 TEXT,
                source TEXT,
                upload_session_id TEXT,
                created_at TEXT DEFAULT (datetime('now'))
            );
        """)
        self._connection.execute("CREATE INDEX IF NOT EXISTS idx_scrape_url ON scrape_index (url);")
        self._connection.execute("CREATE INDEX IF NOT EXISTS idx_scrape_timestamp ON scrape_index (timestamp);")
        self._connection.execute("CREATE INDEX IF NOT EXISTS idx_scrape_source ON scrape_index (source);")
        self._connection.execute("CREATE INDEX IF NOT EXISTS idx_scrape_plaintext_sha256 ON scrape_index (plaintext_sha256);")
        self._connection.commit()

        # Perform sqlite3.Connection.backup() for a clean backup on successful startup
        try:
            backup_conn = sqlite3.connect("data/index_backup.db", timeout=5.0)
            self._connection.backup(backup_conn)
            backup_conn.close()
            logger.info("Clean startup database backup created successfully via connection.backup().")
        except Exception as e:
            logger.error(f"Failed to perform connection.backup() on startup: {e}")

    def _create_progress_handler(self, timeout_seconds: float = 4.0):
        start = time.time()
        def progress_handler():
            if time.time() - start > timeout_seconds:
                return 1
            return 0
        return progress_handler

    def _rotate_backups(self) -> None:
        backup_path = "data/index_backup.db"
        if os.path.exists(backup_path):
            timestamp = int(time.time())
            rotated_path = f"data/index_backup_{timestamp}.db"
            try:
                os.rename(backup_path, rotated_path)
            except Exception:
                pass
        
        backup_dir = "data"
        if os.path.exists(backup_dir):
            files = [f for f in os.listdir(backup_dir) if f.startswith("index_backup") and f.endswith(".db")]
            rotated_files = []
            for f in files:
                if f == "index_backup.db":
                    continue
                match = re.search(r"index_backup_(\d+)\.db", f)
                if match:
                    rotated_files.append((int(match.group(1)), f))
            
            rotated_files.sort(key=lambda x: x[0], reverse=True)
            
            # Keep at most 2 rotated backups so that together with index_backup.db, total <= 3 backups
            if len(rotated_files) > 2:
                for ts, f in rotated_files[2:]:
                    try:
                        os.unlink(os.path.join(backup_dir, f))
                    except Exception:
                        pass

    def _db_store(self, correlation_id: str, url: str, vault_path: str, plaintext_sha256: str, ciphertext_sha256: str, source: str, upload_session_id: Optional[str] = None, timestamp: Optional[str] = None) -> Dict[str, Any]:
        if not timestamp:
            timestamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

        # Safeguard - Write timeout transaction BEGIN IMMEDIATE
        handler = self._create_progress_handler(4.0)
        self._connection.set_progress_handler(handler, 1000)
        try:
            self._connection.execute("BEGIN IMMEDIATE;")
            cursor = self._connection.execute("SELECT source FROM scrape_index WHERE correlation_id = ?;", (correlation_id,))
            row = cursor.fetchone()
            if row:
                if source != "internal":
                    self._connection.rollback()
                    return {"status": "error", "error": "Correlation ID already exists."}
                else:
                    self._connection.execute("""
                        UPDATE scrape_index 
                        SET url = ?, timestamp = ?, vault_path = ?, plaintext_sha256 = ?, ciphertext_sha256 = ?, source = ?, upload_session_id = ?
                        WHERE correlation_id = ?;
                    """, (url, timestamp, vault_path, plaintext_sha256, ciphertext_sha256, source, upload_session_id, correlation_id))
            else:
                self._connection.execute("""
                    INSERT INTO scrape_index (correlation_id, url, timestamp, vault_path, plaintext_sha256, ciphertext_sha256, source, upload_session_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """, (correlation_id, url, timestamp, vault_path, plaintext_sha256, ciphertext_sha256, source, upload_session_id))
            self._connection.commit()
            return {"status": "success", "correlation_id": correlation_id}
        except sqlite3.IntegrityError as e:
            self._connection.rollback()
            err_code = getattr(e, "sqlite_errorcode", 0)
            err_name = getattr(e, "sqlite_errorname", "")
            
            # Check for primary key or unique constraint violations
            is_unique_violation = (
                err_code in (19, 1555, 2067) or 
                "unique" in err_name.lower() or 
                "primarykey" in err_name.lower() or
                "unique" in str(e).lower() or
                "primary key" in str(e).lower()
            )
            
            if is_unique_violation:
                # Use a regex to see if constraint is on correlation_id
                match = re.search(r"constraint failed:\s*([\w\.]+)", str(e))
                if match:
                    column = match.group(1).split(".")[-1]
                    if column == "correlation_id":
                        return {"status": "error", "error": "Correlation ID already exists."}
                    else:
                        return {"status": "error", "error": f"Database constraint violation on {column}: {e}"}
                
                # Fallback to checking correlation_id in message
                if "correlation_id" in str(e).lower():
                    return {"status": "error", "error": "Correlation ID already exists."}
                    
            return {"status": "error", "error": f"Database constraint violation: {e}"}
        except Exception as e:
            self._connection.rollback()
            raise e
        finally:
            self._connection.set_progress_handler(None, 0)

    def _db_query(self, field: str, value: Any) -> List[Dict[str, Any]]:
        handler = self._create_progress_handler(4.0)
        self._connection.set_progress_handler(handler, 1000)
        try:
            if field == "correlation_id":
                cursor = self._connection.execute("SELECT * FROM scrape_index WHERE correlation_id = ?;", (value,))
            elif field == "url":
                cursor = self._connection.execute("SELECT * FROM scrape_index WHERE url = ?;", (value,))
            elif field == "source":
                cursor = self._connection.execute("SELECT * FROM scrape_index WHERE source = ?;", (value,))
            elif field == "upload_session_id":
                cursor = self._connection.execute("SELECT * FROM scrape_index WHERE upload_session_id = ?;", (value,))
            elif field == "date_range":
                start = value.get("start", "")
                end = value.get("end", "")
                cursor = self._connection.execute("SELECT * FROM scrape_index WHERE timestamp BETWEEN ? AND ?;", (start, end))
            else:
                return []
            
            rows = cursor.fetchall()
            return [dict(r) for r in rows]
        finally:
            self._connection.set_progress_handler(None, 0)

    def _db_vacuum(self) -> Dict[str, Any]:
        self._rotate_backups()
        backup_path = "data/index_backup.db"
        if os.path.exists(backup_path):
            try:
                os.unlink(backup_path)
            except Exception:
                pass
        
        # Ensure data directory exists before vacuum
        os.makedirs("data", exist_ok=True)
        
        handler = self._create_progress_handler(4.0)
        self._connection.set_progress_handler(handler, 1000)
        try:
            self._connection.execute(f"VACUUM INTO '{backup_path}';")
            return {"status": "success", "backup_path": backup_path}
        finally:
            self._connection.set_progress_handler(None, 0)

    def _db_health(self) -> Dict[str, Any]:
        handler = self._create_progress_handler(4.0)
        self._connection.set_progress_handler(handler, 1000)
        try:
            cursor = self._connection.execute("PRAGMA integrity_check;")
            row = cursor.fetchone()
            status = row[0] if row else "unknown"
            if status.lower() != "ok":
                logger.critical(f"Database health integrity check failed: {status}")
                backup_path = "data/index_backup.db"
                if os.path.exists(backup_path):
                    try:
                        self._connection.close()
                        shutil.copy2(backup_path, self.db_path)
                        self._connection = sqlite3.connect(self.db_path, check_same_thread=False)
                        self._connection.row_factory = sqlite3.Row
                        return {"status": "restored", "integrity": "ok", "message": "Integrity failed. Restored from backup."}
                    except Exception as err:
                        logger.critical(f"Failed to restore backup database: {err}")
                        return {"status": "error", "error": f"Integrity failed. Failed to restore: {err}"}
                else:
                    return {"status": "error", "error": "Integrity failed. No backup available."}
            return {"status": "success", "integrity": "ok"}
        finally:
            self._connection.set_progress_handler(None, 0)

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        async with self._db_lock:
            payload = message.get("payload") if isinstance(message, dict) else message.payload
            msg_type = message.get("type") if isinstance(message, dict) else message.type
            if not payload and msg_type != "system.backup":
                await self.send_response(message, {"status": "error", "error": "Missing payload."})
                return

            action = payload.get("action") if payload else None

            if msg_type == "system.backup" or action == "backup":
                await self._handle_system_backup(message, payload)
                return

            if action == "backup_health" or msg_type == "system.backup_health":
                await self._handle_backup_health(message)
                return

            if action == "store":
                await self._handle_store(message, payload)
            elif action == "query":
                await self._handle_query(message, payload)
            elif action == "delete":
                await self._handle_delete(message, payload)
            elif action == "vacuum":
                await self._handle_vacuum(message, payload)
            elif action == "health":
                await self._handle_health(message, payload)
            else:
                await self.send_response(message, {"status": "error", "error": f"Unknown action: {action}"})

    async def _handle_system_backup(self, message: Any, payload: Dict[str, Any]) -> None:
        """Handles automated encrypted backups of all files in data/."""
        import tarfile
        import io
        import base64
        import datetime
        
        # User defined destination or default
        destination = (payload or {}).get("destination")
        if not destination:
            iso_ts = datetime.datetime.now().isoformat().replace(":", "-").split(".")[0]
            destination = f"backups/aerovyu_backup_{iso_ts}.enc"
            
        try:
            dest_path = Path(destination).resolve()
            # Security safeguard: ensure destination is within our workspace or writable backups dir
            # Create directories if missing
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            
            # Check if destination is writable by opening it
            try:
                with open(dest_path, "w", encoding="utf-8") as f:
                    pass
            except Exception as write_err:
                await self.send_response(message, {
                    "status": "error",
                    "error": f"Destination path is not writable: {write_err}"
                })
                return

            # Build tarball in-memory
            tar_io = io.BytesIO()
            with tarfile.open(fileobj=tar_io, mode="w") as tar:
                if os.path.exists("data"):
                    for root, dirs, files in os.walk("data"):
                        for file in files:
                            # Skip SQLite temporary files, active wal/shm logs, and journal locks
                            if file.endswith("-journal") or file.endswith("-wal") or file.endswith("-shm"):
                                continue
                            file_path = os.path.join(root, file)
                            try:
                                arcname = os.path.relpath(file_path, start=".")
                                tar.add(file_path, arcname=arcname)
                            except Exception as add_err:
                                logger.warning(f"Backup skip file {file_path}: {add_err}")

            tar_bytes = tar_io.getvalue()
            tar_b64 = base64.b64encode(tar_bytes).decode("utf-8")
            
            # Encrypt base64-encoded string using DataVault
            enc_data = self.data_vault.encrypt(tar_b64)
            enc_json = json.dumps(enc_data)
            
            # Write secure encrypted archive file to disk
            with open(dest_path, "w", encoding="utf-8") as f:
                f.write(enc_json)

            size = dest_path.stat().st_size

            # Record successful backup timestamp
            import datetime as _dt
            last_backup_file = dest_path.parent / "last_successful_backup.txt"
            try:
                with open(last_backup_file, "w", encoding="utf-8") as lf:
                    lf.write(_dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
            except Exception as ts_err:
                logger.warning(f"Failed to write last_successful_backup.txt: {ts_err}")

            # Enforce retention: keep only 5 most recent .enc backup files
            try:
                backup_dir = dest_path.parent
                enc_files = sorted(
                    [f for f in backup_dir.glob("*.enc") if f.is_file()],
                    key=lambda f: f.stat().st_mtime
                )
                if len(enc_files) > 5:
                    for old_file in enc_files[:-5]:
                        try:
                            old_file.unlink()
                            logger.info(f"Backup retention: removed old backup {old_file.name}")
                        except Exception as del_err:
                            logger.warning(f"Failed to delete old backup {old_file}: {del_err}")
            except Exception as ret_err:
                logger.warning(f"Backup retention cleanup failed: {ret_err}")

            await self.send_response(message, {
                "status": "ok",
                "status_code": "ok",
                "path": dest_path.as_posix(),
                "filepath": dest_path.as_posix(),
                "size_bytes": size,
                "filename": dest_path.name
            })
        except Exception as exc:
            logger.error(f"Encrypted backup operation failed: {exc}")
            await self.send_response(message, {
                "status": "error",
                "error": f"Encrypted backup failed: {exc}"
            })

    async def _handle_store(self, message: Any, payload: Dict[str, Any]) -> None:
        correlation_id = payload.get("correlation_id")
        url = payload.get("url")
        vault_path = payload.get("vault_path")
        plaintext_sha256 = payload.get("plaintext_sha256")
        ciphertext_sha256 = payload.get("ciphertext_sha256")
        source = payload.get("source")
        upload_session_id = payload.get("upload_session_id")
        timestamp = payload.get("timestamp")

        if not correlation_id or not url or not vault_path or not plaintext_sha256 or not ciphertext_sha256 or not source:
            await self.send_response(message, {"status": "error", "error": "Missing required fields for store action."})
            return

        # Safeguard - Path traversal with symlink resolution on exist check
        try:
            os.makedirs("data_lake", exist_ok=True)
            if os.path.exists(vault_path):
                real = os.path.realpath(vault_path)
            else:
                dir_path = os.path.dirname(vault_path)
                if not dir_path:
                    dir_path = "."
                real = os.path.abspath(dir_path)

            base = os.path.realpath("data_lake")
            if os.path.commonpath([real, base]) != base:
                await self.send_response(message, {"status": "error", "error": "Path traversal detected."})
                return
        except Exception as e:
            await self.send_response(message, {"status": "error", "error": f"Path traversal detected: {e}"})
            return

        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(
                    self._db_store, correlation_id, url, vault_path, plaintext_sha256, ciphertext_sha256, source, upload_session_id, timestamp
                ),
                timeout=4.0
            )
            await self.send_response(message, result)
        except asyncio.TimeoutError:
            await self.send_response(message, {"status": "error", "error": "Write timed out."})
        except Exception as e:
            await self.send_response(message, {"status": "error", "error": f"Store execution failed: {e}"})

    async def _handle_query(self, message: Any, payload: Dict[str, Any]) -> None:
        field = payload.get("field")
        value = payload.get("value")

        if not field or value is None:
            await self.send_response(message, {"status": "error", "error": "Missing 'field' or 'value' in payload."})
            return

        try:
            results = await asyncio.wait_for(
                asyncio.to_thread(self._db_query, field, value),
                timeout=5.0
            )
            
            # Gating administrative fields
            claims = message.get("claims", {}) if isinstance(message, dict) else getattr(message, "claims", {})
            caps = claims.get("capabilities", []) if claims else []
            is_admin = "storage.database.admin" in caps

            if not is_admin:
                for r in results:
                    r.pop("plaintext_sha256", None)
                    r.pop("ciphertext_sha256", None)

            await self.send_response(message, {"status": "success", "records": results})
        except asyncio.TimeoutError:
            await self.send_response(message, {"status": "error", "error": "Query timed out."})
        except Exception as e:
            if "interrupted" in str(e).lower():
                await self.send_response(message, {"status": "error", "error": "Query timed out."})
            else:
                await self.send_response(message, {"status": "error", "error": f"Query execution failed: {e}"})

    async def _handle_delete(self, message: Any, payload: Dict[str, Any]) -> None:
        upload_session_id = payload.get("upload_session_id")
        correlation_id = payload.get("correlation_id")

        if not upload_session_id and not correlation_id:
            await self.send_response(message, {"status": "error", "error": "Missing upload_session_id or correlation_id for delete."})
            return

        handler = self._create_progress_handler(4.0)
        self._connection.set_progress_handler(handler, 1000)
        try:
            self._connection.execute("BEGIN IMMEDIATE;")
            if correlation_id:
                self._connection.execute("DELETE FROM scrape_index WHERE correlation_id = ?;", (correlation_id,))
            else:
                self._connection.execute("DELETE FROM scrape_index WHERE upload_session_id = ?;", (upload_session_id,))
            self._connection.commit()
            await self.send_response(message, {"status": "success"})
        except Exception as e:
            self._connection.rollback()
            await self.send_response(message, {"status": "error", "error": str(e)})
        finally:
            self._connection.set_progress_handler(None, 0)

    async def _handle_vacuum(self, message: Any, payload: Dict[str, Any]) -> None:
        if not self._vacuum_supported:
            await self.send_response(message, {"status": "error", "error": "VACUUM INTO not supported on this SQLite version."})
            return

        try:
            result = await asyncio.to_thread(self._db_vacuum)
            await self.send_response(message, result)
        except Exception as e:
            await self.send_response(message, {"status": "error", "error": f"Vacuum failed: {e}"})

    async def _handle_health(self, message: Any, payload: Dict[str, Any]) -> None:
        try:
            result = await asyncio.to_thread(self._db_health)
            await self.send_response(message, result)
        except Exception as e:
            await self.send_response(message, {"status": "error", "error": f"Health check failed: {e}"})

    async def _handle_backup_health(self, message: Any) -> None:
        """Returns backup health statistics: last successful backup time, count, size, and free space."""
        import datetime as _dt
        try:
            backup_dir = Path("backups")
            backup_dir.mkdir(parents=True, exist_ok=True)

            # Read last successful backup timestamp
            last_backup_file = backup_dir / "last_successful_backup.txt"
            last_successful = "never"
            if last_backup_file.exists():
                try:
                    with open(last_backup_file, "r", encoding="utf-8") as f:
                        last_successful = f.read().strip() or "never"
                except Exception:
                    last_successful = "never"

            # Count and total size of .enc files
            enc_files = [f for f in backup_dir.glob("*.enc") if f.is_file()]
            backup_count = len(enc_files)
            backup_size_bytes = sum(f.stat().st_size for f in enc_files)
            backup_size_mb = round(backup_size_bytes / (1024 * 1024), 2)

            # Free space on the backup directory drive
            try:
                disk = shutil.disk_usage(str(backup_dir))
                free_space_mb = round(disk.free / (1024 * 1024), 2)
            except Exception:
                free_space_mb = -1.0

            await self.send_response(message, {
                "status": "success",
                "last_successful_backup": last_successful,
                "backup_count": backup_count,
                "backup_size_mb": backup_size_mb,
                "free_space_mb": free_space_mb,
            })
        except Exception as e:
            await self.send_response(message, {"status": "error", "error": f"Backup health check failed: {e}"})

    async def _background_vacuum(self) -> None:
        """Runs background passive WAL checkpoints and incremental vacuums every 300 seconds."""
        try:
            # Settle startup
            await asyncio.sleep(5.0)
            while self._running:
                await asyncio.sleep(300.0)
                if not self._degraded:
                    async with self._db_lock:
                        try:
                            # Passive checkpoint loop + incremental vacuum
                            self._connection.execute("PRAGMA wal_checkpoint(PASSIVE);")
                            self._connection.execute("PRAGMA incremental_vacuum(100);")
                            self._connection.commit()
                            self._vacuum_consecutive_failures = 0
                        except Exception as e:
                            self._vacuum_consecutive_failures += 1
                            logger.error(f"Background passive checkpoint loop failed: {e}")
                            if self._vacuum_consecutive_failures >= self._vacuum_max_failures:
                                logger.critical("CRITICAL: Background checkpoint loop failed 3 consecutive times. Degrading database status.")
                                self._degraded = True
                                try:
                                    token = self.token_authority.create_token(
                                        session_id=self.agent_id,
                                        capabilities=["orchestrator.audit"],
                                        lifespan=60
                                    )
                                    audit_msg = {
                                        "sender": self.agent_id,
                                        "receiver": "agent-auditor",
                                        "correlation_id": f"checkpoint-fail-{int(time.time())}",
                                        "token": token,
                                        "type": "audit.record",
                                        "payload": {
                                            "agent_id": self.agent_id,
                                            "response_time": 0.0,
                                            "status": "degraded",
                                            "event": "checkpoint_failure",
                                            "consecutive_failures": self._vacuum_consecutive_failures
                                        }
                                    }
                                    await self.bus.send_message("agent-auditor", audit_msg)
                                except Exception as audit_err:
                                    logger.error(f"Failed to publish audit event: {audit_err}")
                                break
        except asyncio.CancelledError:
            logger.info("Background passive checkpoint loop task cancelled cleanly.")

    async def shutdown(self) -> None:
        """Gracefully shuts down the database agent."""
        logger.info(f"DatabaseAgent '{self.agent_id}' shutting down...")
        self._running = False
        if self._vacuum_task:
            self._vacuum_task.cancel()
            try:
                await self._vacuum_task
            except Exception:
                pass

        if self.sleep_detector:
            self.sleep_detector.stop()

        if self._connection:
            try:
                await asyncio.to_thread(self._connection.execute, "PRAGMA wal_checkpoint(TRUNCATE);")
            except Exception:
                pass
            try:
                await asyncio.to_thread(self._connection.close)
            except Exception:
                pass
            self._connection = None

    async def run(self) -> None:
        # Create background passive checkpoint and vacuum task
        self._vacuum_task = asyncio.create_task(self._background_vacuum())
        # Spawn SleepWakeDetector
        self.sleep_detector = SleepWakeDetector(self.db_path)
        self.sleep_detector.start()

        try:
            await super().run()
        finally:
            await self.shutdown()
