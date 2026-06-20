import asyncio
import logging
import os
import time
import sys
import subprocess
from pathlib import Path
from typing import Dict, List, Any, Union, Optional

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu.agents.minifier")


class Minifier(BaseAgent):
    """Minifier reduces Python code size by stripping comments and whitespace while preserving SPDX headers and docstrings."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        super().__init__(agent_id, ["engineering.minify"], bus, token_authority, wiki_index)

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        """Minifies a proposed staging file, tests importing, and compares size outcomes."""
        payload = message.get("payload") if isinstance(message, dict) else message.payload

        staging_file = payload.get("staging_file")
        if not staging_file:
            await self.send_response(message, {"status": "error", "error": "Missing 'staging_file' in payload."})
            return

        file_path = Path(staging_file)
        if not file_path.exists():
            await self.send_response(message, {"status": "error", "error": f"Staging file '{staging_file}' not found."})
            return

        try:
            content = file_path.read_text(encoding="utf-8")
        except Exception as e:
            await self.send_response(message, {"status": "error", "error": f"Failed to read staging file: {e}"})
            return

        original_size = len(content.encode("utf-8"))

        lines = content.splitlines()
        minified_lines = []
        in_docstring = False
        docstring_char = None

        for line in lines:
            stripped = line.strip()

            # 1. Preserve SPDX headers
            if stripped.startswith("# SPDX") or stripped.startswith("#SPDX"):
                minified_lines.append(line.rstrip())
                continue

            # 2. Skip blank lines
            if not stripped:
                continue

            # 3. Skip inline comments on their own line
            if stripped.startswith("#"):
                continue

            # 4. Handle docstrings (triple-quoted strings)
            if not in_docstring:
                # Check for start of triple-quotes
                if stripped.startswith('"""') or stripped.startswith("'''"):
                    q = '"""' if stripped.startswith('"""') else "'''"
                    # Check if it ends on same line
                    rest = stripped[3:]
                    if q in rest:
                        minified_lines.append(line.rstrip())
                    else:
                        in_docstring = True
                        docstring_char = q
                        minified_lines.append(line.rstrip())
                else:
                    minified_lines.append(line.rstrip())
            else:
                minified_lines.append(line.rstrip())
                if docstring_char in stripped:
                    in_docstring = False
                    docstring_char = None

        minified_code = "\n".join(minified_lines)
        minified_size = len(minified_code.encode("utf-8"))

        # Save minified code
        minified_file_path = file_path.parent / f"{file_path.stem}.min.py"
        try:
            minified_file_path.write_text(minified_code, encoding="utf-8")
        except Exception as e:
            await self.send_response(message, {"status": "error", "error": f"Failed to write minified file: {e}"})
            return

        # Check for cross-staging imports in the minified code
        has_cross_staging_imports = False
        import ast as py_ast
        try:
            tree = py_ast.parse(minified_code)
            for node in py_ast.walk(tree):
                if isinstance(node, py_ast.ImportFrom):
                    if node.level and node.level > 0:
                        has_cross_staging_imports = True
                        break
                    if node.module and (node.module == "staging" or node.module.startswith("staging.")):
                        has_cross_staging_imports = True
                        break
                elif isinstance(node, py_ast.Import):
                    for name in node.names:
                        if name.name == "staging" or name.name.startswith("staging."):
                            has_cross_staging_imports = True
                            break
                    if has_cross_staging_imports:
                        break
        except Exception as parse_err:
            logger.warning(f"Failed to parse minified code for cross-staging import check: {parse_err}")

        if has_cross_staging_imports:
            logger.warning("Skipping import validation for cross-staging dependencies")
            reduction_percentage = 0.0
            if original_size > 0:
                reduction_percentage = ((original_size - minified_size) / original_size) * 100.0
            
            await self.send_response(message, {
                "status": "success",
                "original_size": original_size,
                "minified_size": minified_size,
                "reduction_percentage": round(reduction_percentage, 2),
                "minified_file": str(minified_file_path),
                "import_test_skipped": True
            })
            return

        # Safeguard – Import test on minified code
        stem = minified_file_path.stem
        safe_stem = stem.replace(".", "_")
        test_harness_content = f"""
import importlib.util
import sys
try:
    spec = importlib.util.spec_from_file_location('{safe_stem}', '{minified_file_path.as_posix()}')
    module = importlib.util.module_from_spec(spec)
    sys.modules['{safe_stem}'] = module
    spec.loader.exec_module(module)
    print("MIN_IMPORT_SUCCESS")
except Exception as e:
    print(f"Import failed: {{e}}")
    sys.exit(1)
"""
        harness_path = file_path.parent / f"test_min_import_{stem}.py"
        try:
            harness_path.write_text(test_harness_content, encoding="utf-8")
            env = os.environ.copy()
            env["PYTHONPATH"] = os.path.abspath(".")
            res_proc = subprocess.run(
                [sys.executable, str(harness_path)],
                capture_output=True,
                text=True,
                timeout=5.0,
                env=env
            )

            # Cleanup test import file
            if harness_path.exists():
                harness_path.unlink()

            if res_proc.returncode != 0 or "MIN_IMPORT_SUCCESS" not in res_proc.stdout:
                if minified_file_path.exists():
                    minified_file_path.unlink()
                error_msg = res_proc.stderr or res_proc.stdout or "Minified import validation failed."
                await self.send_response(message, {
                    "status": "error",
                    "error": "Minification broke imports. Original file untouched.",
                    "details": error_msg
                })
                return

        except subprocess.TimeoutExpired:
            if harness_path.exists():
                harness_path.unlink()
            if minified_file_path.exists():
                minified_file_path.unlink()
            await self.send_response(message, {
                "status": "error",
                "error": "Minified import test timed out after 5.0 seconds."
            })
            return
        except Exception as e:
            if harness_path.exists():
                harness_path.unlink()
            if minified_file_path.exists():
                minified_file_path.unlink()
            await self.send_response(message, {
                "status": "error",
                "error": f"Unexpected error during minified import validation: {e}"
            })
            return

        reduction_percentage = 0.0
        if original_size > 0:
            reduction_percentage = ((original_size - minified_size) / original_size) * 100.0

        # Success response
        await self.send_response(message, {
            "status": "success",
            "original_size": original_size,
            "minified_size": minified_size,
            "reduction_percentage": round(reduction_percentage, 2),
            "minified_file": str(minified_file_path)
        })
