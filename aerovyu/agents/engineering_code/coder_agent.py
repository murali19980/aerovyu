import asyncio
import logging
import os
import time
import uuid
import ast
import sys
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Any, Union, Optional

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu.agents.coder")


class CoderAgent(BaseAgent):
    """CoderAgent handles secure Python code generation, syntax validation, and test harness execution."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        ollama_worker: Any,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        super().__init__(agent_id, ["engineering.code"], bus, token_authority, wiki_index)
        self.ollama_worker = ollama_worker
        self.max_tokens = 2048
        self.max_lines = 500

        # Safeguard – Staging cleanup on startup
        self._cleanup_staging()

    def _cleanup_staging(self) -> None:
        """Scans staging/ directory and removes files older than 7 days."""
        staging_dir = Path("staging")
        if not staging_dir.exists():
            return

        throttle_file = staging_dir / ".last_cleanup"
        if throttle_file.exists():
            try:
                stored_time = float(throttle_file.read_text(encoding="utf-8").strip())
                if time.time() - stored_time < 3600:
                    logger.info("Staging cleanup skipped (throttled).")
                    return
            except Exception as e:
                logger.warning(f"Failed to read staging/.last_cleanup: {e}")

        cutoff = time.time() - 7 * 86400
        for item in staging_dir.glob("**/*"):
            if item.is_file() and item.name != ".last_cleanup":
                try:
                    mtime = item.stat().st_mtime
                    if mtime < cutoff:
                        item.unlink()
                        logger.info(f"Staging cleanup removed: {item.name}")
                except Exception as e:
                    logger.warning(f"Failed to remove stale staging file {item.name}: {e}")

        try:
            # Ensure the directory exists before writing to it (e.g. if deleted)
            staging_dir.mkdir(parents=True, exist_ok=True)
            throttle_file.write_text(str(time.time()), encoding="utf-8")
        except Exception as e:
            logger.warning(f"Failed to write staging/.last_cleanup: {e}")

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        """Processes a code generation task, compiles it, runs import/dummy call test harness, and returns outcomes."""
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        token = message.get("token") if isinstance(message, dict) else message.token
        correlation_id = message.get("correlation_id") if isinstance(message, dict) else message.correlation_id

        task = payload.get("task")
        file_name = payload.get("file_name")
        overwrite = payload.get("overwrite", False)

        if not task or not file_name:
            await self.send_response(message, {"status": "error", "error": "Missing 'task' or 'file_name' in payload."})
            return

        # Ensure staging/ directory exists
        Path("staging").mkdir(parents=True, exist_ok=True)

        stem = Path(file_name).stem
        suffix = Path(file_name).suffix
        timestamp = int(time.time())

        # Safeguard – Duplicate avoidance
        path = Path("staging") / file_name
        if path.exists() and not overwrite:
            file_name = f"{stem}_{timestamp}{suffix}"
            path = Path("staging") / file_name

        # Safeguard - Backup logic
        if overwrite:
            backup_candidates = [
                Path("aerovyu/agents") / file_name,
                Path("mindmesh/agents") / file_name,
                Path("staging") / file_name
            ]
            for candidate in backup_candidates:
                if candidate.exists():
                    backup_dir = Path("staging/backups")
                    backup_dir.mkdir(parents=True, exist_ok=True)
                    backup_path = backup_dir / f"{file_name}.{timestamp}.bak"
                    try:
                        shutil.copy2(candidate, backup_path)
                        logger.info(f"Backup created for {candidate} to {backup_path}")
                    except Exception as e:
                        logger.error(f"Failed to create backup for {candidate}: {e}")

        # Call OllamaWorker with safeguards
        system_prompt = (
            "You are a professional Python engineer. Write modular, safe code using only standard libraries. "
            "Return ONLY valid Python code, no explanations, no markdown fences."
        )

        try:
            # Handle possible custom OllamaWorker mock signatures gracefully
            res = await self.ollama_worker.enqueue(system_prompt, task, timeout=30.0)
        except TypeError:
            res = await self.ollama_worker.enqueue(system_prompt, task)

        content = res.get("content", "")

        # Strip markdown code fences if generated by the LLM
        if content.startswith("```python"):
            content = content[9:]
        elif content.startswith("```"):
            content = content[3:]
        if content.endswith("```"):
            content = content[:-3]
        content = content.strip()

        # Safeguard – Line limit truncation
        lines = content.splitlines()
        if len(lines) > self.max_lines:
            truncated_lines = lines[:self.max_lines]
            truncated_lines.append("# [TRUNCATED] Code exceeds 500 lines. Request a more specific task.")
            content = "\n".join(truncated_lines)

        # Run ast.parse() validation
        try:
            tree = ast.parse(content)
            func_names = [node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]
        except SyntaxError as syntax_err:
            await self.send_response(message, {
                "status": "error",
                "error": f"Generated code has syntax errors: {syntax_err}",
                "details": str(syntax_err)
            })
            return

        # Write code to staging
        try:
            path.write_text(content, encoding="utf-8")
        except Exception as e:
            await self.send_response(message, {"status": "error", "error": f"Failed to write file to staging: {e}"})
            return

        # Write test harness
        test_harness_content = f"""
import importlib.util
import sys
import inspect

sys.path.insert(0, 'staging')

try:
    spec = importlib.util.spec_from_file_location('{stem}', 'staging/{file_name}')
    module = importlib.util.module_from_spec(spec)
    sys.modules['{stem}'] = module
    spec.loader.exec_module(module)
"""
        for func_name in func_names:
            test_harness_content += f"""
    try:
        sig = inspect.signature(module.{func_name})
        args = []
        for param in sig.parameters.values():
            if param.default is not inspect.Parameter.empty:
                continue
            # Pass dummy arguments based on type annotations or default to 0/empty
            args.append(0)
        module.{func_name}(*args)
    except Exception as call_err:
        print(f"Warning calling {func_name}: {{call_err}}")
"""
        test_harness_content += """
    print("TEST_HARNESS_SUCCESS")
except Exception as err:
    print(f"Harness execution failed: {err}")
    sys.exit(1)
"""
        harness_path = Path("staging") / f"test_{file_name}"
        try:
            harness_path.write_text(test_harness_content, encoding="utf-8")
            
            # Execute test harness via subprocess
            env = os.environ.copy()
            env["PYTHONPATH"] = os.path.abspath(".")
            res_proc = subprocess.run(
                [sys.executable, str(harness_path)],
                capture_output=True,
                text=True,
                timeout=5.0,
                env=env
            )

            # Cleanup test harness file
            if harness_path.exists():
                harness_path.unlink()

            if res_proc.returncode != 0 or "TEST_HARNESS_SUCCESS" not in res_proc.stdout:
                error_msg = res_proc.stderr or res_proc.stdout or "Test harness execution failed."
                await self.send_response(message, {
                    "status": "error",
                    "error": f"Test harness validation failed: {error_msg}",
                    "details": error_msg
                })
                return

        except subprocess.TimeoutExpired:
            if harness_path.exists():
                harness_path.unlink()
            await self.send_response(message, {
                "status": "error",
                "error": "Test harness timed out after 5.0 seconds.",
                "details": "Execution timeout"
            })
            return
        except Exception as e:
            if harness_path.exists():
                harness_path.unlink()
            await self.send_response(message, {
                "status": "error",
                "error": f"Unexpected error during test harness validation: {e}"
            })
            return

        # Publish "code.proposed" event
        try:
            await self.bus.send_message("agent-auditor", {
                "sender": self.agent_id,
                "receiver": "agent-auditor",
                "correlation_id": correlation_id,
                "token": token,
                "type": "code.proposed",
                "payload": {
                    "file_proposal": True,
                    "file_name": file_name,
                    "staging_path": f"staging/{file_name}",
                    "timestamp": time.time()
                }
            })
        except Exception as e:
            logger.warning(f"Failed to publish code.proposed to auditor: {e}")

        # Return success response
        await self.send_response(message, {
            "status": "success",
            "file_name": file_name,
            "staging_path": f"staging/{file_name}",
            "test_passed": True
        })
