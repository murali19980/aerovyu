import os
import re
from pathlib import Path
from typing import Dict, Any

# Root folder is the parent of the aerovyu package directory
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def parse_dotenv(env_path: Path) -> Dict[str, str]:
    """Pure Python parsing fallback for .env files."""
    env_vars = {}
    if not env_path.exists():
        return env_vars

    with open(env_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            # Ignore empty lines and comments
            if not line or line.startswith("#"):
                continue
            # Match Key=Value pattern
            match = re.match(r"^\s*([\w.-]+)\s*=\s*(.*)\s*$", line)
            if match:
                key, val = match.groups()
                # Remove optional surrounding quotes
                val = val.strip()
                if (val.startswith('"') and val.endswith('"')) or (
                    val.startswith("'") and val.endswith("'")
                ):
                    val = val[1:-1]
                env_vars[key] = val
    return env_vars


def parse_yaml(yaml_path: Path) -> Dict[str, Any]:
    """Pure Python parsing fallback for simple YAML config files (key: value)."""
    config = {}
    if not yaml_path.exists():
        return config

    # Attempt pyyaml first if installed
    try:
        import yaml

        with open(yaml_path, "r", encoding="utf-8") as f:
            loaded = yaml.safe_load(f)
            if isinstance(loaded, dict):
                return loaded
    except ImportError:
        pass

    # Fallback standard parsing
    with open(yaml_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            # Look for basic key-value lines
            if ":" in line:
                key, val = line.split(":", 1)
                key = key.strip()
                val = val.split("#", 1)[0].strip()  # Strip trailing comment
                # Strip string quotes
                if (val.startswith('"') and val.endswith('"')) or (
                    val.startswith("'") and val.endswith("'")
                ):
                    val = val[1:-1]
                # Convert numeric values
                if val.isdigit():
                    config[key] = int(val)
                elif val.lower() == "true":
                    config[key] = True
                elif val.lower() == "false":
                    config[key] = False
                else:
                    config[key] = val
    return config


# Default Config
DEFAULT_CONFIG = {
    "bus_queue_size": 100,
    "token_lifespan": 3600,
    "keys_dir": "keys",
    "ollama_model": "llama3",
    "log_level": "INFO",
}


def get_config() -> Dict[str, Any]:
    """Loads consolidated configurations from config/kernel.yaml and config/.env.

    Sets up keys and paths properly, resolving them against the project root.
    """
    config_dir = PROJECT_ROOT / "config"
    yaml_path = config_dir / "kernel.yaml"
    env_path = config_dir / ".env"

    # 1. Start with defaults
    final_config = DEFAULT_CONFIG.copy()

    # 2. Try loading .env variables into environment if not already present
    env_vars = parse_dotenv(env_path)
    for k, v in env_vars.items():
        if k not in os.environ:
            os.environ[k] = v

    # 3. Parse kernel.yaml settings
    yaml_config = parse_yaml(yaml_path)
    for k, v in yaml_config.items():
        if k in final_config:
            final_config[k] = v

    # 4. Environment variable overrides (e.g. AEROVYU_LOG_LEVEL overrides log_level)
    if "AEROVYU_LOG_LEVEL" in os.environ:
        final_config["log_level"] = os.environ["AEROVYU_LOG_LEVEL"]
    if "AEROVYU_KEYS_DIR" in os.environ:
        final_config["keys_dir"] = os.environ["AEROVYU_KEYS_DIR"]
    if "AEROVYU_OLLAMA_MODEL" in os.environ:
        final_config["ollama_model"] = os.environ["AEROVYU_OLLAMA_MODEL"]

    # 5. Resolve relative path for keys directory
    keys_path = Path(final_config["keys_dir"])
    if not keys_path.is_absolute():
        keys_path = PROJECT_ROOT / keys_path

    # Ensure keys directory exists
    keys_path.mkdir(parents=True, exist_ok=True)
    final_config["keys_dir_path"] = keys_path

    return final_config
