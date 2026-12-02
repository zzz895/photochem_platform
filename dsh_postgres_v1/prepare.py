"""Install only skill + plugin patch, preserving the old Chroma code/config."""

from pathlib import Path
import os
import json
import shutil
from datetime import datetime

ROOT = Path(__file__).resolve().parent
home = Path(
    os.environ.get("DSH_HOME", str(ROOT.parent / "deepseek_harness_demo/dsh_data"))
)
target = home / "skills/photochemistry-literature/SKILL.md"
if target.exists():
    backup = ROOT / "skill_backups" / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    backup.mkdir(parents=True)
    shutil.copy2(target, backup / "SKILL.md")
target.parent.mkdir(parents=True, exist_ok=True)
shutil.copy2(ROOT / "skills/photochemistry-literature/SKILL.md", target)
(ROOT / "literature.patch.yml").write_text(
    "- insert:\n    - id: photochemistry-literature\n      name: "
    + json.dumps(str(ROOT / "plugin.mjs"))
    + "\n"
)
print(
    "Skill 已更新（同名替换）；启动 DSH 时只加载本包 literature.patch.yml，不叠加旧版。"
)
