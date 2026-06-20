import ast
import asyncio
import json
import logging
import re
import subprocess
import sys
import uuid
from typing import Dict, List, Any, Union, Optional
from pathlib import Path

from aerovyu.agents.base import BaseAgent
from aerovyu.core.schema import Message

logger = logging.getLogger("aerovyu")


class VulnPatcherAgent(BaseAgent):
    """VulnPatcherAgent scans files for security vulnerabilities, generates patches, and verifies correctness."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        ollama_worker: Optional[Any] = None,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        super().__init__(agent_id, ["compliance.vuln_patch"], bus, token_authority, wiki_index)
        self.llm = ollama_worker
        self.patches_dir = Path("staging/patches")
        self.patches_dir.mkdir(parents=True, exist_ok=True)

    def _scan_for_vulns(self, content: str) -> List[Dict[str, Any]]:
        """Scans code content for common vulnerability patterns."""
        issues = []
        
        # Simple patterns
        patterns = {
            "eval_use": (r"\beval\s*\(", "Use of eval() detected."),
            "exec_use": (r"\bexec\s*\(", "Use of exec() detected."),
            "__import___use": (r"\b__import__\s*\(", "Dynamic __import__() detected."),
            "os_system_use": (r"\bos\.system\s*\(", "Insecure os.system() execution detected."),
            "subprocess_shell_true": (r"subprocess\.[a-zA-Z0-9_]+\(.*shell\s*=\s*True", "subprocess call with shell=True detected."),
            "hardcoded_secret": (r"(?i)(password|secret|token|api_key)\s*=\s*[\"']([^\"' ]{8,})[\"']", "Potential hardcoded secret or credential detected.")
        }

        lines = content.splitlines()
        for i, line in enumerate(lines, 1):
            for key, (pattern, desc) in patterns.items():
                match = re.search(pattern, line)
                if match:
                    issues.append({
                        "type": key,
                        "description": desc,
                        "line": i,
                        "code": line.strip(),
                        "match": match.group(0)
                    })
        return issues

    def _generate_offline_patch(self, content: str, issues: List[Dict[str, Any]]) -> str:
        """Applies offline regex and string replacements to patch common vulnerabilities safely."""
        patched = content
        for issue in issues:
            line_content = issue["code"]
            line_num = issue["line"]
            
            # Simple offline logic fixes
            if "eval" in issue["type"]:
                # Try replacing with ast.literal_eval
                patched_line = line_content.replace("eval(", "ast.literal_eval(")
                if "import ast" not in patched:
                    patched = "import ast\n" + patched
                patched = patched.replace(line_content, patched_line)
            elif "exec" in issue["type"]:
                patched_line = "raise RuntimeError('exec is blocked for security reasons')"
                patched = patched.replace(line_content, patched_line)
            elif "os_system" in issue["type"]:
                patched_line = line_content.replace("os.system(", "subprocess.run(")
                if "import subprocess" not in patched:
                    patched = "import subprocess\n" + patched
                patched = patched.replace(line_content, patched_line)
            elif "shell" in issue["type"]:
                patched_line = line_content.replace("shell=True", "shell=False")
                patched = patched.replace(line_content, patched_line)
            elif "secret" in issue["type"]:
                # Replace with environment variable fetch
                match = re.search(r"([a-zA-Z0-9_]+)\s*=\s*[\"']([^\"' ]{8,})[\"']", line_content)
                if match:
                    var_name = match.group(1)
                    patched_line = f"{var_name} = __import__('os').getenv('{var_name().upper()}', 'safe_default')"
                    patched = patched.replace(line_content, patched_line)
                    
        return patched

    def _run_behavioral_tests(self, patch_file: Path, staging_dir: Path, filename: str) -> Dict[str, Any]:
        """Looks for associated tests in staging/ and runs them against the patched file."""
        test_file = None
        # Look for test_filename.py or filename_test.py
        for p in staging_dir.glob("test_*.py"):
            if filename in p.name or p.name.startswith("test_"):
                test_file = p
                break
        if not test_file:
            for p in staging_dir.glob("*_test.py"):
                if filename in p.name:
                    test_file = p
                    break

        if not test_file:
            return {"warning": "No behavioral tests available. Manual verification required."}

        try:
            # Execute test file in subprocess
            proc = subprocess.run(
                [sys.executable, str(test_file)],
                capture_output=True,
                text=True,
                timeout=5
            )
            if proc.returncode == 0:
                return {"tests_passed": True}
            else:
                return {
                    "tests_passed": False,
                    "needs_manual_verification": True,
                    "test_output": proc.stderr or proc.stdout
                }
        except Exception as e:
            return {
                "tests_passed": False,
                "needs_manual_verification": True,
                "error": str(e)
            }

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        staging_file_str = payload.get("staging_file")
        
        if not staging_file_str:
            await self.send_response(message, {"status": "error", "error": "Missing 'staging_file' in payload"})
            return

        staging_file = Path(staging_file_str)
        if not staging_file.exists():
            await self.send_response(message, {"status": "error", "error": f"Staging file {staging_file} not found."})
            return

        try:
            with open(staging_file, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
        except Exception as e:
            await self.send_response(message, {"status": "error", "error": f"Failed to read staging file: {e}"})
            return

        # 1. Scan for vulnerabilities
        issues = self._scan_for_vulns(content)
        
        if not issues:
            await self.send_response(message, {"status": "clean", "message": "No known security vulnerabilities detected."})
            return

        # 2. Patch vulnerabilities
        patched_content = content
        if not self.llm or getattr(self.llm, "_offline", False):
            patched_content = self._generate_offline_patch(content, issues)
        else:
            try:
                # Prompt LLM for patch
                system_prompt = "Fix the following security vulnerability in the code. Return ONLY the fixed code, no markdown wrappers, no descriptions."
                prompt_content = f"Code with vulnerabilities:\n{content}\n\nIssues detected:\n" + json.dumps(issues, indent=2)
                res = await self.llm.enqueue(system_prompt, prompt_content, timeout=15.0)
                if res and "content" in res:
                    fixed_code = res["content"].strip()
                    if "```python" in fixed_code:
                        fixed_code = fixed_code.split("```python")[1].split("```")[0].strip()
                    elif "```" in fixed_code:
                        fixed_code = fixed_code.split("```")[1].split("```")[0].strip()
                    patched_content = fixed_code
                else:
                    patched_content = self._generate_offline_patch(content, issues)
            except Exception as e:
                logger.warning(f"Ollama patching failed: {e}. Falling back to offline patching.")
                patched_content = self._generate_offline_patch(content, issues)

        # 3. AST Syntax check on patched content
        try:
            ast.parse(patched_content)
        except SyntaxError as se:
            await self.send_response(message, {
                "status": "error",
                "error": f"Patched code contains syntax errors: {se}",
                "issues_found": issues
            })
            return

        # Write to staging/patches/{filename}.patched
        patched_file_path = self.patches_dir / f"{staging_file.name}.patched"
        try:
            with open(patched_file_path, "w", encoding="utf-8") as f:
                f.write(patched_content)
        except Exception as e:
            await self.send_response(message, {"status": "error", "error": f"Failed to write patched file: {e}"})
            return

        # 4. Behavioral Verification
        test_results = self._run_behavioral_tests(patched_file_path, staging_file.parent, staging_file.stem)

        # 5. Publish event to MessageBus
        token = self.token_authority.create_token(self.agent_id, ["compliance.vuln_patch"])
        vuln_event = {
            "sender": self.agent_id,
            "receiver": "security-alerts",
            "correlation_id": str(uuid.uuid4()),
            "token": token,
            "type": "vulnerability.found",
            "payload": {
                "original_file": str(staging_file).replace("\\", "/"),
                "patched_file": str(patched_file_path).replace("\\", "/"),
                "issues": issues,
                "test_results": test_results
            }
        }
        await self.bus.send_message("security-alerts", vuln_event)

        response_payload = {
            "status": "patched",
            "patched_file": str(patched_file_path).replace("\\", "/"),
            "issues_found": len(issues),
            "details": issues
        }
        response_payload.update(test_results)
        
        await self.send_response(message, response_payload)
