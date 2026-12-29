# Work Studio · 个人工作室 3D 仿真数字孪生工作台

零外部 Python 依赖、内置 Three.js WebGL 的多用户 3D 仿真数字孪生工作台，支持本机 Mac 桌面运行与 Linux / Docker 服务器常驻部署。

## 核心能力

- **3D 科技指挥中心（Three.js WebGL）**
  - 深空暗色指挥中心主题（支持一键切换浅色主题、3D / 2D 视图切换）。
  - 实时 3D 射线拾取（悬停遥测 Tooltip + 点击飞镜聚焦/弹窗）、`全景 / 主核 / 机柜 / 俯视` 预设机位与副屏自动巡航。
  - 智能节能降频（交互 `60fps` → 活跃 `24fps` → 静置 30s `12fps` → 切后台/暂停 `0fps`）。
- **多源 AI 与企业协同聚合**
  - 统一接入 Codex、Orca、Paseo、Antigravity、Claude Code、Mac 桌面记录、飞书、禅道、Jenkins、企业邮箱。
  - 跨源「当前待办」收件箱（阻塞中 / 高优先级 / 飞书提及 / 其他待办 / 需配置）、支持 2 小时暂缓与一键复制恢复命令。
  - 精准新阻塞项桌面通知与柔和提示音。
- **回放、周趋势与一键日报**
  - 10 分钟粒度「工作回放」（全天 / 工作时段 08:00–20:00）、历史回放态实时物件自动置灰防错乱。
  - 近 7 天趋势柱状对比视图（`/trend` 历史缓存），点击任意一天柱子直接跳转回放。
  - 一键生成结构化 Markdown 今日工作日报（支持在线微调、复制与导出 `.md`）。
- **多用户认证与 SQLite 数据隔离**
  - 内置 `sqlite3` WAL 数据库 + 加盐 `PBKDF2-HMAC-SHA256` 认证 + `HttpOnly` Session Cookie。
  - 管理员用户管理后台（新增/禁用/改角色/重置密码/删除）、每用户独立 IMAP 邮箱配置与专属上报令牌（`POST /api/ingest`）。

## 快速开始

### 1. 构建单文件可执行包
```bash
bash build.sh
```

### 2. 本机常驻运行
```bash
python3 dist/WorkStudio --daemon --host 127.0.0.1 --port 18990
```
打开 `http://127.0.0.1:18990/`（初始管理员 `admin` / `Admin@2026`，登录后请立即修改密码）。

### 3. Linux / Docker 服务器部署（含 HTTPS 反代）
```bash
STUDIO_ADMIN_PASS="你的强密码" docker compose up -d --build
```
- 生产环境反代与常驻模板位于 [deploy/](deploy/)：
  - `deploy/Caddyfile`（自动 Let's Encrypt HTTPS）
  - `deploy/nginx.conf`（Nginx TLS 反向代理）
  - `deploy/work-studio.service`（Linux `systemd` 常驻单元）
- 内置登录防爆破限流（同一 IP + 账号 5 分钟内连续失败 5 次自动锁定 5 分钟并返回 `HTTP 429`）与 SQLite 安全审计日志（管理员可在「用户管理 → 安全审计日志」查看）。

### 4. 多机自动上报客户端（Collector Agent）
登录工作台 → 右上角「账号」复制你的专属 `ingestToken`，在 Mac 或任意 Linux 开发机上运行：
```bash
# 单次测试上报
python3 dist/WorkStudio --collect --server https://studio.example.com --token <你的Token> --machine macbook-pro --once

# 一键安装为后台常驻服务（自动适配 macOS launchd / Linux systemd --user）
bash scripts/install-collector.sh https://studio.example.com <你的Token> macbook-pro
```
同一账号多台机器同时上报时，服务端会自动按日期合并各台机器的活动时间轴与服务状态。

## 常用环境变量

| 变量 | 说明 | 默认值 |
| --- | --- | --- |
| `STUDIO_DB_PATH` | SQLite 数据库文件路径 | `~/.config/work-studio/studio.db` |
| `STUDIO_ADMIN_USER` | 首次启动初始化的管理员用户名 | `admin` |
| `STUDIO_ADMIN_PASS` | 首次启动初始化的管理员密码 | `Admin@2026` |
| `STUDIO_IMAP_HOST` | 全局环境变量模式 IMAP 服务器 | `imap.exmail.qq.com` |
| `STUDIO_IMAP_PORT` | IMAP SSL 端口 | `993` |
| `STUDIO_IMAP_USER` | 邮箱账号 | 空 |
| `STUDIO_IMAP_PASS` | 邮箱密码 / 客户端专用密码 | 空 |
