# cxm.qzz.io

MCdianhei 的个人站点：记录一些服务器、网络和日常折腾，也放文章、照片和一点生活痕迹。

- 中文站：<https://cxm.qzz.io/>
- English：<https://cxm.qzz.io/en/>

这个仓库包含站点前端、私密控制台页面和后端源码。服务器上实际运行的内容、数据和密钥不在仓库里。

## 功能

**前台**

- 卡片式首页：介绍、此刻、文章、关于、公开问答、留言、匿名提问、照片墙，内容由后端动态返回
- 桌面端（≥1040px）三栏布局：左侧导航、中间卡片、右侧信息栏；文章和照片查看会占用右侧栏
- 手机端：底部导航；文章和照片进入全屏页面，不再使用居中弹窗
- 文章：简单 Markdown 子集，支持 giscus（GitHub Discussions）评论
- 留言板：支持普通留言（提交后需站主审核）和 giscus 评论；控制台可回复、展示、隐藏、删除
- 照片墙：多相册、缩略图懒加载、点击才加载原图，每张照片支持 giscus 评论
- 匿名提问与公开问答
- 「此刻」卡片展示城市级位置、约 20km 模糊范围、海拔、手机电量和香橙派运行状态
- 「关于」卡片点赞：动画、累计总数、每个 IP 每天最多 20 次
- 访问统计：Cloudflare Web Analytics，并在「介绍」卡片展示近 7 天访问折线图
- 深色模式：右上角太阳/月亮按钮切换，默认跟随系统，手动选择后记住偏好；深色下调整了卡片、侧边栏、文章/照片全屏页、地图瓦片、giscus 评论和图表配色
- 中英双语：`/en/` 英文站，右上角切换；文章提供 `Show the translation` / `Show the original` 切换和翻译来源标注
- 文章、卡片、信息栏、照片说明通过 Cloudflare Workers AI 自动翻译并缓存，原文修改后自动失效

**控制台**

- 路径：`/monitor/`，密码登录，管理员会话 7 天有效
- 分区：设备、历史轨迹、电量、留言审核、卡片、信息栏、文章、照片墙
- 设备监控：实时状态、位置、当前应用、截图、历史轨迹、电量折线、通知
- 内容管理：首页卡片、信息栏、文章、照片与相册、留言审核、问答
- 截图请求、截屏会话、通知发送、自动清理
- 监控客户端断网时使用本地 outbox 缓存并自动补传

## 技术栈

| 部分 | 技术 |
| --- | --- |
| 前端 | 原生 HTML / CSS / JavaScript，Leaflet 1.9.4（本地文件），内联 SVG 图标 |
| 评论 | giscus（GitHub Discussions） |
| 后端 | Python、FastAPI、Uvicorn、SQLite WAL |
| 多语言 | 前端字典 + Cloudflare Workers AI + SQLite 翻译缓存 |
| 访问统计 | Cloudflare Web Analytics + GraphQL API |
| 实时通道 | WebSocket |
| 部署 | systemd、nginx、Cloudflare Tunnel/代理 |

## 目录结构

```text
.
├── index.html              首页入口
├── assets/
│   ├── style.css           首页样式
│   ├── logo.svg            矢量 Logo
│   ├── favicon.svg         站点图标
│   ├── vendor/             Leaflet 本地文件
│   └── cert/               证书（已脱敏）、收款码、Telegram 二维码
├── monitor/
│   └── index.html          私密控制台页面
├── backend/
│   ├── app/main.py         后端主程序（API、数据库、设备监控、翻译等）
│   ├── ctl.py              命令行管理工具
│   ├── provision.py        设备初始化脚本
│   └── requirements.txt
├── robots.txt
├── LICENSE
└── README.md
```

## 快速开始

### 前端

前端是纯静态文件，修改 `index.html` 里的 `API_BASE` 为你的后端地址后，用任意静态服务器即可预览。`/en/` 由 nginx 重写为同一份 `index.html`，前端按路径识别语言。

### 后端

```bash
cd backend
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt

# 在 backend/.env 中配置环境变量后启动
. .env
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

常用环境变量（敏感值只存放在服务器 `.env`，仓库不包含）：

| 变量 | 用途 |
| --- | --- |
| `MONITOR_DB` / `MONITOR_DATA_DIR` | SQLite 数据库路径与数据目录 |
| `MONITOR_ADMIN_TOKEN` / `MONITOR_VIEWER_TOKEN` | 管理端/监看端令牌 |
| `MONITOR_CONSOLE_PASSWORD_HASH` | 控制台登录密码的 PBKDF2 哈希 |
| `MONITOR_SCREENSHOT_RETENTION_DAYS` / `MONITOR_RETENTION_DAYS` | 自动清理天数 |
| `MONITOR_CF_API_TOKEN`、`MONITOR_CF_ACCOUNT_ID`、`MONITOR_CF_SITE_TAG` | Cloudflare 访问统计 |
| `MONITOR_CF_AI_TOKEN` 或 `MONITOR_CF_API_KEY` + `MONITOR_CF_AUTH_EMAIL` | Workers AI 翻译凭据 |
| `MONITOR_CF_AI_MODEL` | 翻译模型（默认 `@cf/meta/llama-3.3-70b-instruct-fp8-fast`） |
| `MONITOR_GISCUS_REPO`、`MONITOR_GISCUS_REPO_ID`、`MONITOR_GISCUS_CATEGORY` | giscus 评论配置 |

### giscus

仓库开启 Discussions 并安装 [giscus App](https://github.com/apps/giscus) 即可；后端会自动读取可用讨论分类。

## 隐私与说明

- 首页「此刻」只展示城市级位置和约 20km 范围，不公开精确坐标
- 普通留言提交后为待审核状态，站主审核后才公开
- 点赞按 IP 哈希记录每日次数，不保存明文 IP
- 控制台、设备令牌、API Key、管理员令牌等均在服务器 `.env` 中，不在本仓库
- 证书图片已遮挡头像、姓名、身份证号、准考证号、二维码和校验码；原始证书文件不应上传

## License

- 本仓库代码采用 **MIT License**，见 [LICENSE](LICENSE)。
- 除非另有说明，个人创作内容仍归 © 2026 MCdianhei 所有，不包含在 MIT 授权范围内，包括但不限于文章、照片、证书图片、收款码以及其他个人图片/作品。
- 第三方依赖遵循各自协议：Leaflet 为 BSD-2-Clause。

## 致谢

- [Leaflet](https://leafletjs.com/)（BSD-2-Clause）
- [giscus](https://giscus.app/)
- [Cloudflare Workers AI](https://workers.cloudflare.com/) / Web Analytics
