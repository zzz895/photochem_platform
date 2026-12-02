from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import app, db, ensure_rag_store
from rag_vector_bridge import initialize

with app.app_context():
    ensure_rag_store()
    initialize(db)
    db.session.commit()
    print("向量任务表和最小权限已配置；原有文献、标注、VIS09 索引未修改。")
