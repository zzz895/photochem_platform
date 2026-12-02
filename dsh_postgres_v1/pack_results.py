"""Only results and tool traces; never bundle credentials or server backups."""

from pathlib import Path
from datetime import datetime
import zipfile

ROOT = Path(__file__).resolve().parent
folder = ROOT / "result"
folder.mkdir(exist_ok=True)
target = folder / (
    "postgres_results_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f") + ".zip"
)
with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
    for area in (folder, ROOT / "tool_calls"):
        for p in area.rglob("*"):
            if p.is_file() and not p.is_symlink() and p.suffix in {".json", ".log"}:
                z.write(p, str(p.relative_to(ROOT)))
print(target)
