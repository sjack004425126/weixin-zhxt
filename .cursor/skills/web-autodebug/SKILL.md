---
name: web-autodebug
description: 本项目前后端联调拿调试信息的标准接法。后端看 backend/logs/app.log 代替用户 cmd 窗口，前端小程序用 wechatide-skill 复现（automator 操作 + debugger 拿 console/network/截图）。Use when 后端报错要查日志、小程序页面空白或登录失败要复现、需要 curl 探活 health 接口、或不确定用户 cmd 窗口与开发者工具控制台能否直接看到时。
---

# Web 项目自动调试接法

适用本仓库：后端 FastAPI `127.0.0.1:3050`（见 `backend/init/config.py` AppConfig PORT，docker-compose 对外同端口，反代指向 `127.0.0.1:3050`，勿改），前端为微信小程序 `frontend/`（`utils/request.js` 中 `development: http://127.0.0.1:3050`，`production: https://m.qdndd.com.cn`；本仓库无 Vite / 无 `frontend/vite.config.js`）。

核心结论：**用户自己起的 cmd 窗口，Agent 看不到**。后端用 `app.log` 文件代替控制台，前端小程序在开发者工具模拟器里重操作一遍，再用 wechatide-skill 取数。

## 1. 后端：读 `app.log`，不读用户 cmd 窗口

### 原理（`backend/main.py:41 setup_logging()` 模块顶层执行）
- 双写：`RotatingFileHandler(backend/logs/app.log)` + `StreamHandler(控制台)`。
- 绝对路径：`E:\MyPrj\weixin-zhxt\backend\logs\app.log`（10MB 轮转，保留 5 个备份）。
- 开发环境根/文件/控制台三处统一为 `DEBUG`，生产为 `INFO`；`create_app()` 内只调级别，不再调 `logging.basicConfig`（会清空已有 handler）。
- 实时性：`logging.Handler.emit()` 每次写完都会 `flush()`，请求进来即落盘，不用等进程退出。`tail -n` 读到的是实时内容。

### main.py 实时落盘三要素（换项目时照抄）
1. `setup_logging()` 必须在模块顶层执行，不要只放在 `if __name__ == "__main__"` 里。uvicorn 以 `main:app` 导入时 `__name__` 不是 `__main__`，放错位置会导致文件 handler 根本没挂上。
2. 根 logger 级别必须 `<=` handler 级别。根是 `INFO` 会先拦掉 `DEBUG`，即使 file_handler 设了 `DEBUG` 也收不到。三处统一设 `DEBUG`（查完可改回 `INFO`）。
3. 防重复挂载：`python main.py` 会让本文件被导入两次（一次 `__main__`，一次 uvicorn 的 `main:app`），不加守卫每条日志在 `app.log` 里写两遍。写法是先扫 `root_logger.handlers`，已有同路径的 `RotatingFileHandler` 就只提级别后直接返回，不再 `addHandler`。
4. 业务代码一律用 `logging.getLogger(__name__).info/debug/error(...)`，不要用 `print()`——`print` 只进控制台，不进 `app.log`。
5. 调试期不要开 `uvicorn --reload` 双进程写同一个文件，会交错和翻倍；单进程 `python main.py` 即可。

### 标准动作
```bash
# 尾部 20 行：看最后一次启动与报错
tail -n 20 backend/logs/app.log
# 后端是否活着
curl -s http://127.0.0.1:3050/health
# 连接池 + Redis 是否正常（路由在 backend/main.py health_pool）
curl -s http://127.0.0.1:3050/health/pool
# 按时间点过滤（用户报“几点几分调了哪个接口”时用）
grep "2026-11-22 09:2" backend/logs/app.log | tail -n 50
```

### 接口直调（先排除后端问题）
```bash
curl -s http://127.0.0.1:3050/exame/_health -H "Authorization: Bearer <token>" | head -c 2000; echo
```
说明：本仓库登录均需微信 `code`/短信码，没有无码直调的账号密码接口；先用 `/health` + `/health/pool` 确认后端活着，再按具体业务接口带 token 直调。期望均为 `{"success":true,...}` 信封（见 zhxt-api-standard）。

### 边界（必须告诉用户）
- `app.log` 里**没有** uvicorn 那 4 行（`Started server process / Waiting for application startup / Application startup complete / Uvicorn running`），那是 uvicorn 自己的 stdout，只在用户 cmd 窗口可见。`grep uvicorn app.log` 结果为 0 是正常的。
- 相同业务日志在文件里会出现**两次**（file + console 两个 handler 都挂在 root 上），查问题时按时间去重看即可。
- 改完 `main.py` 日志级别必须让用户重启后端（`Ctrl+C` 后重跑 `python main.py`）才生效；`DEBUG` 会让文件刷得更快、体积更大，查完可改回 `INFO`。
- 备选（只有查 `DEBUG` 又不想改代码时）：让用户 cmd 加重定向 `python main.py > logs\console.log 2>&1`，再读 `console.log`。

## 2. 前端：小程序走 wechatide-skill，不走内置浏览器 + Vite

### 原理
- 本仓库前端是微信小程序 `frontend/`（app.json / packageStudent/...），不是 Vite Web 页，没有 `http://127.0.0.1:5173`，也没有 `/login → /dashboard` 网页路由。
- 小程序的复现/取数统一走 `wechatide-skill`：`automator` 做跳转/点击/输入/断言，`debugger` 读 console/network/截图。不要用 `browser_navigate` 打开 5173，那个端口在本项目不存在。
- `curl 3050` 返回 200 只证明后端活着；真正的小程序报错必须在开发者工具模拟器里重操作一遍。

### 标准动作（先经 initializer 开窗，再进对应 scene）
```bash
wechatide -c Cursor open_project_window --project E:\MyPrj\weixin-zhxt\frontend
wechatide -c Cursor automation_navigate --project E:\MyPrj\weixin-zhxt\frontend --page <目标页路径>
wechatide -c Cursor automation_element_action --project E:\MyPrj\weixin-zhxt\frontend --selector <选择器> --action tap
wechatide -c Cursor get_simulator_console --project E:\MyPrj\weixin-zhxt\frontend --command "grep -i error"
wechatide -c Cursor get_simulator_network --project E:\MyPrj\weixin-zhxt\frontend --command "grep -n ."
wechatide -c Cursor simulator_screenshot --project E:\MyPrj\weixin-zhxt\frontend
```
- 选择器不确定时先 `automation_page_action --action querySelectorAll` 核对。
- 截图统一用 `simulator_screenshot`（唯一推荐方式）。

### 本项目说明
- 小程序登录依赖微信 `wx.login` code / 短信码，没有 `admin / qdndd@123456` 这种网页账号直填；复现登录问题时按真实小程序流程走（必要时用测试号）。
- 出问题时按 wechatide-skill 要求带上下文移交：当前页、selector、复现步骤、已采集截图路径。

## 3. 找你要什么信息（三件套）

- 后端：出问题的时间点 + 调的哪个接口（精确到分钟即可，直接 grep `app.log`）。
- 前端：小程序哪一页 + 操作到第几步 + 复现用的哪个账号/角色（登录依赖微信 code/短信码，没有网页账号可直填，必要时用测试号）。
- 不要让用户贴 cmd 窗口截图；小程序侧的现象按第 2 节自己复现取数。

## 4. 自检清单

- [ ] 先 `curl /health` + `/health/pool`，确认后端活着再碰前端
- [ ] 后端先直调接口，区分是接口问题还是页面问题
- [ ] 前端一定在开发者工具模拟器里完整重操作一遍，不猜用户本机工具的状态
- [ ] 选择器不确定先 `querySelectorAll` 核对，不盲目重试
- [ ] 日志级别动过 `main.py` 就提醒用户重启后端
