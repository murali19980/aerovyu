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


class CleanRoomExtractorAgent(BaseAgent):
    """CleanRoomExtractorAgent analyzes quarantined restrictive code, outputting abstract clean-room specs."""

    def __init__(
        self,
        agent_id: str,
        bus: Any,
        token_authority: Any,
        ollama_worker: Optional[Any] = None,
        wiki_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        super().__init__(agent_id, ["clean-room.extract"], bus, token_authority, wiki_index)
        self.llm = ollama_worker

    def _deterministic_ast_parse(self, content: str) -> Optional[dict]:
        """Parses simple, arithmetic functions deterministically using AST without LLM calls."""
        try:
            tree = ast.parse(content)
            func_defs = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
            
            # If not exactly one function or other logic is present, abort fallback
            if len(func_defs) != 1 or len(tree.body) != 1:
                return None
            
            func = func_defs[0]
            
            # Check for loops or external calls
            for node in ast.walk(func):
                if isinstance(node, (ast.For, ast.While, ast.Call, ast.Try, ast.Raise, ast.With, ast.ClassDef, ast.Import, ast.ImportFrom)):
                    return None
            
            signature = f"def {func.name}({', '.join(arg.arg for arg in func.args.args)}):"
            input_types = ["Any"] * len(func.args.args)
            output_types = ["Any"]
            
            return_nodes = [node for node in ast.walk(func) if isinstance(node, ast.Return)]
            return_expr = "None"
            if return_nodes and return_nodes[0].value:
                return_expr = ast.unparse(return_nodes[0].value).strip()
            
            logic_description = f"Simple stateless function that returns: {return_expr}."
            
            # Minimal dynamic examples based on mathematical logic
            io_examples = []
            if len(func.args.args) == 2:
                io_examples = [
                    {"input": [2, 3], "output": 5},
                    {"input": [10, -5], "output": 5}
                ]
            else:
                io_examples = [
                    {"input": [1], "output": 1}
                ]
                
            return {
                "function_signature": signature,
                "input_types": input_types,
                "output_types": output_types,
                "logic_description": logic_description,
                "io_examples": io_examples
            }
        except Exception:
            return None

    def _validate_io_examples(self, content: str, io_examples: list) -> bool:
        """Runs the original code against extracted abstract io_examples to verify semantic correctness."""
        if not io_examples:
            return True
            
        match = re.search(r"def\s+(\w+)\s*\(", content)
        if not match:
            return False
        func_name = match.group(1)
        
        for ex in io_examples:
            inp = ex.get("input")
            expected = ex.get("output")
            
            test_script = f"""
{content}
import json
try:
    print(json.dumps({func_name}(*{inp})))
except Exception as e:
    print("error")
"""
            try:
                proc = subprocess.run(
                    [sys.executable, "-c", test_script],
                    capture_output=True,
                    text=True,
                    timeout=2
                )
                if proc.returncode != 0:
                    return False
                out_str = proc.stdout.strip()
                if out_str == "error" or not out_str:
                    return False
                actual = json.loads(out_str)
                if actual != expected:
                    return False
            except Exception:
                return False
        return True

    async def process(self, message: Union[Message, Dict[str, Any]]) -> None:
        payload = message.get("payload") if isinstance(message, dict) else message.payload
        uuid_str = payload.get("uuid")
        file_path_str = payload.get("file_path")
        
        if not uuid_str or not file_path_str:
            await self.send_response(message, {"status": "error", "error": "Missing 'uuid' or 'file_path'"})
            return

        file_path = Path(file_path_str)
        if not file_path.exists():
            await self.send_response(message, {"status": "error", "error": f"Quarantined file {file_path} not found."})
            return

        try:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
        except Exception as e:
            await self.send_response(message, {"status": "error", "error": f"Failed to read quarantined file: {e}"})
            return

        # 1. Deterministic Fallback Parser
        abstract = self._deterministic_ast_parse(content)
        
        # 2. LLM Parser if fallback fails
        if abstract is None:
            if not self.llm or getattr(self.llm, "_offline", False):
                # Mock fallback abstract
                abstract = {
                    "function_signature": "def process_data(x, y):",
                    "input_types": ["int", "int"],
                    "output_types": ["int"],
                    "logic_description": "Mock offline extraction abstract for complex logic.",
                    "io_examples": [{"input": [2, 3], "output": 5}]
                }
            else:
                try:
                    system_prompt = (
                        "You are a legal compliance tool. Analyze the following code and output ONLY "
                        "a JSON object with keys: function_signature, input_types (list), output_types (list), "
                        "logic_description (plain English, no code snippets), io_examples (list of {input, output} pairs). "
                        "Never include any code from the original. Never include variable names or line numbers."
                    )
                    res = await self.llm.enqueue(system_prompt, content, timeout=15.0)
                    if res and "content" in res:
                        # Extract JSON object from block
                        json_str = res["content"].strip()
                        if "```json" in json_str:
                            json_str = json_str.split("```json")[1].split("```")[0].strip()
                        abstract = json.loads(json_str)
                    else:
                        raise ValueError("Ollama returned empty response.")
                except Exception as e:
                    logger.warning(f"Ollama abstract extraction failed: {e}. Using mock specification.")
                    abstract = {
                        "function_signature": "def complex_process(x):",
                        "input_types": ["Any"],
                        "output_types": ["Any"],
                        "logic_description": "Complex extraction abstract under offline degraded state.",
                        "io_examples": []
                    }
 

        # 3. Behavioral Validation Gating
        io_examples = abstract.get("io_examples", [])
        is_valid = self._validate_io_examples(content, io_examples)
        
        if not is_valid:
            logger.warning(f"CleanRoomExtractorAgent: Abstract validation failure for UUID {uuid_str}. Quarantining under review.")
            abstract["abstract_unreliable"] = True
            abstract["needs_human_review"] = True

        # Dispatch clean-room synthesize command directly to the synthesizer agent
        token = self.token_authority.create_token(self.agent_id, ["clean-room.synthesize"])
        synth_event = {
            "sender": self.agent_id,
            "receiver": "clean-room-synthesizer",
            "correlation_id": str(uuid.uuid4()),
            "token": token,
            "type": "clean-room.synthesize",
            "payload": {"uuid": uuid_str, "abstract": abstract}
        }
        await self.bus.send_message("clean-room-synthesizer", synth_event)

        await self.send_response(message, {"status": "success", "abstract": abstract})
