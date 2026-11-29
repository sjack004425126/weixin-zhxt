"""
本地测试实例启动器（仅供 Agent 自动化调试用）

与 backend/main.py 的区别：
- 强制走 uvicorn 单进程（不用 --reload，避免双进程写同一个 app.log）
- 端口可用环境变量覆盖（默认 3150，不占用用户正在跑的 3050）
- app.log 级别保持 DEBUG，方便抓日志

用法：
    python scripts/run_test_server.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("FASTAPI_ENV", "development")

import uvicorn  # noqa: E402

from main import app  # noqa: E402

if __name__ == "__main__":
    port = int(os.getenv("TEST_PORT", "3150"))
    print(f"[test_server] starting on 127.0.0.1:{port}", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
