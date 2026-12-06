"""Branch acceptance entry point. Keep the GOAL_CASES line emitted by the browser."""
from pathlib import Path
import subprocess
import sys

root = Path(__file__).resolve().parent
result = subprocess.run(['node', str(root/'browser_check.cjs'), sys.argv[1]], cwd=root, timeout=35)
raise SystemExit(result.returncode)
