"""无需启动模型或数据库即可导出前端接口契约。"""

import json
from pathlib import Path

from reportweave.interfaces.api.app import app

if __name__ == "__main__":
    target = Path(__file__).resolve().parents[1] / "web" / "openapi.json"
    target.write_text(json.dumps(app.openapi(), ensure_ascii=False, indent=2), encoding="utf8")
