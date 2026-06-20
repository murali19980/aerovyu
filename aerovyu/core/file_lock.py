import os
from pathlib import Path


async def acquire_lock(file_path: str) -> bool:
    """Acquires an exclusive advisory lock by atomically creating a '.lock' file.

    This function wraps the atomic OS-level exclusive write action to ensure safe, non-blocking
    asynchronous execution.

    Args:
        file_path: File system path to protect.

    Returns:
        True if the lock was successfully acquired, False otherwise.
    """
    lock_path = file_path + ".lock"
    try:
        # 'x' mode triggers exclusive creation, failing atomically if file exists
        with open(lock_path, "x") as f:
            f.write(str(os.getpid()))
        return True
    except FileExistsError:
        return False
    except Exception:
        return False


def release_lock(file_path: str) -> None:
    """Releases the lock on the target file by deleting its '.lock' file.

    Args:
        file_path: File system path of the locked file.
    """
    lock_path = file_path + ".lock"
    try:
        if os.path.exists(lock_path):
            os.remove(lock_path)
    except Exception:
        pass
