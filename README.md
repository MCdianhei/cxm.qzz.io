# cxm.qzz.io

MCdianhei 的个人站点：记录一些服务器、网络和日常折腾，也放文章、照片和一点生活痕迹。

- 中文站：<https://cxm.qzz.io/>
- English：<https://cxm.qzz.io/en/>

这个仓库是一个可以直接复用到自己网站的项目：**前端静态站点 + 独立后端 API + 私密控制台**。前端可以放 nginx、GitHub Pages 或 Cloudflare Pages，后端可以放自己的服务器（香橙派、VPS、NAS 都可以），两边通过 `assets/config.js` 里的 API 地址连接。

## 功能

**前台**

- 卡片式首页：介绍、此刻、文章、关于、公开问答、留言、匿名提问、照片墙，内容由后端动态返回
- 手机/窄屏：卡片像一叠照片一样可左右跟手滑动切换（回弹/切换动画、支持循环与键盘方向键）；侧边只有一个图标按钮，点击展开侧边抽屉导航（不再挤占底部导航）
- 深链接与路由：每张卡片、文章、照片都有独立路径（`/now`、`/about`、`/posts`、`/posts/{slug}`、`/photos`、`/photos/{id}`、`/guestbook` 等），支持浏览器前进后退、刷新停留在当前页面、文章/照片「复制链接」；`/fr/` 等语言前缀可组合（如 `/en/posts/slug`）
- SEO：动态更新标题/描述/canonical/OG/Twitter 卡片、JSON-LD 结构化数据、6 语言 hreflang、动态 `/sitemap.xml` 与 `robots.txt`
- 多语言：支持联合国 6 种官方工作语言（中文、English、Français、Español、Русский、العربية，阿拉伯语 RTL），右上角语言菜单切换并保留当前路由；界面词典 + 内容由 Workers AI 翻译缓存
- 性能：Leaflet 地图按需加载，首屏不再加载地图脚本；静态资源 Service Worker 缓存、PWA manifest/图标、动态 preconnect、图片懒加载与淡入；照片/缩略图长缓存
- 桌面端（≥1040px）三栏布局：左侧导航、中间卡片、右侧信息栏；文章和照片查看会占用右侧栏
- 手机端：浮动底部导航；栏目较多时只显示主要入口 + 「更多」面板（三列网格列出全部栏目），不再横向挤压；文章和照片进入全屏页面
- 深色模式：右上角太阳/月亮切换，默认跟随系统，手动选择后记住偏好；地图瓦片、giscus 评论和图表同步换色
- 多语言：`/en/`、`/fr/`、`/es/`、`/ru/`、`/ar/` 英文/法文/西文/俄文/阿文站，右上角语言菜单切换；文章提供译文/原文切换和翻译来源标注
- 文章：简单 Markdown 子集，支持自建评论（无需 GitHub 账号，复用免费人机检测，支持站主回复/隐藏/删除）
- 留言板：普通留言需站主审核后展示（站内留言/回复）；留言、匿名提问、文章评论和照片评论统一内置免费人机检测（默认零配置工作量证明 PoW，可选配置 Cloudflare Turnstile）
- 照片墙：多相册、缩略图懒加载、点击才加载原图，每张照片支持自建评论
- 匿名提问与公开问答
- 「此刻」卡片展示城市级位置、约 20km 模糊范围、海拔、手机电量、正在听 / 正在做、设备状态区（手机 / 电脑在线、电量、版本、网络、存储与屏幕时间）和香橙派运行状态；精确应用与窗口只在控制台展示，公开页只显示应用类别；「介绍」卡片修复并美化访问趋势图（近 7 天访问/浏览、平滑曲线、悬停数值）
- 「关于」卡片点赞：动画、累计总数、每个 IP 每天最多 20 次
- 访问统计：Cloudflare Web Analytics，并在「介绍」卡片展示近 7 天访问折线图
- 文章、卡片、信息栏、照片说明通过 Cloudflare Workers AI 自动翻译并缓存

**控制台**

- 路径：`/monitor/`，支持密码登录；首次部署会自动进入安装向导
- 分区：设备、历史轨迹、电量、数据看板、通知中心、留言审核、评论审核、卡片、信息栏、文章、草稿箱、照片墙、站点设置
- 数据看板：近 7/14 天访问趋势、点赞趋势、内容统计、设备在线状态、存储占用、最近动态
- 备份与恢复：控制台一键导出完整 zip 备份（数据库全部表 + 照片/截图，服务器保留最近 10 份并支持再次下载），导入 zip 覆盖恢复；建议定期备份
- 文章编辑器：Markdown 工具栏（标题/粗体/斜体/列表/引用/代码/链接/图片/分隔线）、实时预览、字数统计、本地自动暂存与恢复、Ctrl/Cmd+B/I/S 快捷键
- 主题自定义：预设（粉蓝白默认/海洋/森林/落日/薰衣草/极简灰）+ 自定义强调色、粉色、蓝色、浅色/深色背景、背景风格与卡片圆角；保存后前台即时生效
- 一键配对：控制台生成一次性配对二维码（10 分钟有效），手机 App 扫码自动获得 API 地址与设备令牌；设备列表支持重命名、重置令牌、吊销、解绑，并展示平台/客户端版本/共享或暂停状态
- 通知中心：统一汇总新留言、新提问、点赞（按天聚合、节流推送）、文章/照片评论与设备事件，支持已读、删除与未读角标；手机 App 通过 WebSocket + 轮询接收，不依赖 FCM
- 草稿箱：手机分享的文本、快速记录与未发布文章统一管理，标注来源（手机 / 控制台），支持编辑、发布、删除；不做短动态卡片
- 站点设置：站点名称、各语言顶部小字/页脚/描述（中/英/法/西/俄/阿）、API 地址、Cloudflare Analytics site tag、Turnstile site key、主题自定义（giscus 字段仅作旧配置保留）
- 内容管理：首页卡片、信息栏、文章、照片与相册、留言审核、问答
- 设备监控：实时状态、位置、当前应用、正在听/手动状态、屏幕/空闲、存储/今日屏幕时间/信号/步数、截图、历史轨迹、电量折线、通知、地点提醒（Geofence）与到达/离开事件
- 远程操作：截图请求（需手机通知栏确认）、定位请求（需手机通知栏确认，拒绝会回传并计入通知中心）；暂停共享时自动拒绝；暂停共享/开启画面/截屏会话内截图
- 自动清理；监控客户端断网时本地 outbox 缓存并自动补传

## 技术栈

| 部分 | 技术 |
| --- | --- |
| 前端 | 原生 HTML / CSS / JavaScript，Leaflet 1.9.4（本地文件），内联 SVG 图标 |
| 评论 | 自建评论（SQLite + 人机检测 + 控制台审核/回复）；giscus 仅保留为旧配置/可选通知来源 |
| 后端 | Python、FastAPI、Uvicorn、SQLite WAL |
| 多语言 | 前端字典 + Cloudflare Workers AI + SQLite 翻译缓存 |
| 访问统计 | Cloudflare Web Analytics + GraphQL API |
| 实时通道 | WebSocket |
| 部署 | 任意静态托管 + systemd/nginx 或容器；支持 Cloudflare Tunnel/代理 |

## 目录结构

```text
.
├── index.html              首页入口
├── en / fr / es / ru / ar/index.html   各语言站入口（内容与 index.html 相同，供静态托管/无重写服务器使用）
├── 404.html                静态托管 SPA 回退（与 index.html 相同）
├── manifest.webmanifest / sw.js / assets/icon-*.png   PWA 与离线外壳
├── assets/
│   ├── config.js           站点运行时配置（API 地址，部署到新站点时先改这里）
│   ├── style.css           首页样式（含主题变量、侧边菜单、卡片堆叠动画）
│   ├── i18n.js             法/西/俄/阿界面词典
│   ├── logo.svg / favicon.svg / icon-192.png / icon-512.png
│   ├── vendor/             Leaflet、qrcodejs 本地文件
│   └── cert/               证书（已脱敏）、收款码、Telegram 二维码
├── monitor/
│   └── index.html          私密控制台页面（含首次安装向导、站点设置）
├── backend/
│   ├── app/main.py         后端主程序
│   ├── ctl.py              命令行管理工具
│   ├── provision.py        设备初始化脚本
│   ├── requirements.txt
│   └── .env.example        环境变量示例（不含真实密钥）
├── deploy/                 示例 systemd / nginx 配置
├── robots.txt
├── LICENSE
└── README.md
```

## 更新与缓存（重要）

改了 `index.html`、`assets/style.css`、`assets/i18n.js` 或 `assets/config.js` 后，部署前先运行：

```bash
python3 site/version_assets.py
```

该脚本会：
- 给 `style.css` / `i18n.js` / `config.js` 的引用自动加内容哈希 `?v=xxxx`；
- 同步 `en/fr/es/ru/ar/index.html` 与 `404.html`；
- 自动更新 `sw.js` 的缓存版本号和预缓存地址（旧缓存自动清理）。

Service Worker 的导航策略为「短超时网络优先 + 缓存兜底 + 后台更新」：源站正常时总是拿到最新 HTML；回源超时或断网时立即使用缓存外壳；新版部署后浏览器会自动更新 SW 并刷新一次，配合哈希版本号避免 CSS/JS 旧缓存问题。

## 快速开始（类似 Typecho 的安装流程）

### 1. 准备后端

```bash
git clone https://github.com/MCdianhei/cxm.qzz.io.git
cd cxm.qzz.io/backend
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt

# 首次启动前不需要手动生成令牌；直接启动，随后在控制台安装向导里创建
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

生产中建议用 systemd 托管，示例见 `deploy/monitor-backend.service.example`。确保后端目录对运行用户可写（SQLite 数据和 `.env` 都在这里）。如果你希望手动配置环境变量，复制 `.env.example` 为 `.env` 填写即可，注意不要提交到 Git。

**健康检查**：`curl http://127.0.0.1:8000/health`

### 2. 配置前端 API 地址

打开 `assets/config.js`，把 `API_BASE` 改成你的后端地址，例如：

```js
window.SITE_CONFIG = {
  API_BASE: "https://api.example.com"
};
```

如果前端和后端同域，也可以把后端用 nginx 反代到 `/api/`，把 `API_BASE` 设为 `""`，此时前端会请求同源的 `/api/v1/...`。之后也可以登录控制台，在「站点设置」里修改 API 地址并点击「下载 config.js」覆盖该文件。

### 3. 部署前端

把仓库里的前端文件放到静态服务器根目录即可（不要放 `backend/.env`）：

- `index.html`、`404.html`
- `en/index.html`、`fr/index.html`、`es/index.html`、`ru/index.html`、`ar/index.html`
- `assets/`（含 `i18n.js`、`icon-*.png`、`vendor/`）
- `monitor/`
- `robots.txt`、`manifest.webmanifest`、`sw.js`、`sitemap.xml`

### 4. 首次安装控制台

访问 `https://yourdomain.com/monitor/`：

1. 如果后端还没有初始化，会显示「初始化站点」表单
2. 填写站点名称和控制台密码（至少 6 位）
3. 提交后，后端会生成 `admin_token`、`viewer_token` 并写入 `backend/.env`，同时创建 SQLite 数据库
4. 页面会显示一次两个令牌，请妥善保存；之后用刚设置的密码登录

登录后进入「站点设置」，按需填写：

- 站点名称、顶部小字（中/英）、页脚（中/英）、站点描述（中/英）
- Cloudflare Web Analytics 的 site tag（不填则不加载统计脚本）
- giscus 仓库（`owner/repo`）、分类（推荐 `General`，允许普通 GitHub 用户创建首条评论）
- giscus repo id（通常可留空，后端会从 GitHub 自动获取）
- API 地址（用于控制台连接和生成 `config.js`）

> 文章/照片评论、留言均可直接使用，不再依赖 GitHub/giscus：评论保存在后端 SQLite，新评论进入通知中心/Telegram，站主可在控制台「评论审核」中回复、隐藏或删除。giscus 字段和评论通知配置仅保留兼容。

## 部署到自己的服务器

### nginx 示例

`deploy/nginx.conf.example` 提供了最小配置。要点：

```nginx
server {
    listen 80;
    server_name example.com;
    root /var/www/cxm-site;
    index index.html;

    location ^~ /monitor/ {
        add_header X-Robots-Tag "noindex, nofollow" always;
        try_files $uri $uri/ =404;
    }
    location ~ /\.(?!well-known) { deny all; }
    location / { try_files $uri $uri/ =404; }
}
```

- 深链接需要 SPA 回退：`location / { try_files $uri $uri/ /index.html; }`（本仓库 `deploy/nginx-default.conf` 已包含）；`/en/` 等语言目录可直接读各自的 `index.html`
- `/sitemap.xml` 由后端动态生成，nginx 示例已配置反代 `http://127.0.0.1:8000/sitemap.xml`；如使用纯静态托管，可部署仓库中的 `sitemap.xml` 快照或定期更新
- 建议开启 gzip（示例配置已包含）
- 公开后端时建议用 HTTPS；可用 Cloudflare 代理、Cloudflare Tunnel（需要公网入口时不用开放 80/443）或普通 TLS 证书
- 如果后端和前端在同一台服务器，可用 nginx `location /api/` 反代到 `127.0.0.1:8000`，前端 `API_BASE` 留空即可

### systemd

```bash
sudo cp deploy/monitor-backend.service.example /etc/systemd/system/cxm-backend.service
# 修改其中的用户、路径和端口
sudo systemctl daemon-reload
sudo systemctl enable --now cxm-backend
```

后端默认用 SQLite，数据都在 `backend/data/`；备份这个目录即可。

## 部署到 GitHub Pages / Cloudflare Pages

**Pages 只托管静态前端**，后端仍需部署在能公网访问的服务器上（或 Cloudflare Tunnel 暴露）。

### GitHub Pages

1. 先把 `assets/config.js` 的 `API_BASE` 改为你的后端 HTTPS 地址
2. 仓库 Settings → Pages → Source 选 `main` 分支根目录
3. 由于站点使用 `/assets/...`、`/en/` 等绝对路径，建议使用自定义域名或 `<用户名>.github.io` 根域名；如果是项目页 `https://用户名.github.io/仓库名/`，需要自行调整绝对路径
4. `en/index.html` 已经存在，无需额外重写规则；以后修改 `index.html` 后记得同步复制一份到 `en/index.html`
5. 控制台地址为 `https://你的域名/monitor/`；首次打开会走安装向导（前提是 `API_BASE` 指向已启动的后端）

### Cloudflare Pages

1. 仓库连接到 Cloudflare Pages，构建命令留空，输出目录填 `/`
2. 修改 `assets/config.js` 的 `API_BASE` 为后端地址
3. 可选绑定自定义域名；如果使用 Cloudflare Pages 的重写规则，也可以把 `/en/*` 重写到 `/index.html`，但仓库里已经提供 `en/index.html`，不重写也能用

### 备注

- 如果后端长期运行在云端，建议给后端加 HTTPS 和强管理员密码
- 不要把 `backend/.env`、数据库文件或未脱敏证书上传到 Pages/GitHub
- 用户自己的文章、照片、留言和问答都存储在你的后端 SQLite 中，Pages 只负责展示

## 环境变量

完整示例见 `backend/.env.example`。最常用的：

| 变量 | 用途 |
| --- | --- |
| `MONITOR_ADMIN_TOKEN` / `MONITOR_VIEWER_TOKEN` | 管理端/监看端令牌（安装向导自动生成） |
| `MONITOR_CONSOLE_PASSWORD_HASH` | 控制台密码哈希（安装向导自动生成） |
| `MONITOR_DB` / `MONITOR_DATA_DIR` | SQLite 路径与数据目录 |
| `MONITOR_CF_API_TOKEN`、`MONITOR_CF_ACCOUNT_ID`、`MONITOR_CF_SITE_TAG` | Cloudflare 访问折线图 |
| `MONITOR_CF_AI_TOKEN` 或 `MONITOR_CF_API_KEY` + `MONITOR_CF_AUTH_EMAIL` | Workers AI 翻译 |
| `MONITOR_CF_AI_MODEL` | 翻译模型 |
| `MONITOR_RETENTION_DAYS` / `MONITOR_SCREENSHOT_RETENTION_DAYS` | 数据清理天数 |
| `MONITOR_SITE_URL` | 站点对外地址（用于 sitemap/分享链接，默认 `https://cxm.qzz.io`） |
| `MONITOR_CAPTCHA_REQUIRED` | 是否启用人机检测（默认 `1`；设为 `0` 可关闭） |
| `MONITOR_CAPTCHA_POW_DIFFICULTY` | 内置 PoW 难度（默认 `3`，即哈希需以 3 个 0 开头） |
| `MONITOR_TURNSTILE_SECRET_KEY` | 可选：Cloudflare Turnstile secret；与控制台「Turnstile site key」同时填写后启用 Turnstile 替代内置 PoW |
| `MONITOR_GISCUS_WEBHOOK_SECRET` | 可选：GitHub 仓库 Webhook secret，开启评论通知（Webhook 指向 `/api/v1/giscus/webhook`） |
| `MONITOR_GITHUB_TOKEN` | 可选：GitHub Token，后端每 5 分钟轮询 Discussions 评论并写入通知中心（首次运行只记录基线，不刷历史） |
| `MONITOR_PAIRING_TTL` | 可选：配对码有效期（秒，默认 600） |

### 手机端（self-monitor-app）

手机端仅给站主本人使用，权限模型是「设备令牌 + owner 角色」：配对产生的设备令牌只能访问 `/api/v1/owner/*` 与设备上报接口，不是完整 admin token。旧设备 id 2 在升级数据库时自动标记为 owner 设备。

- 一键配对：扫码 / 手动配对码，自动写入 API 地址、令牌与设备名
- 分享到网站：系统分享图片 → 选相册/标题/描述，压缩并生成缩略图后上传照片墙（断网进入本地图片队列）；分享文本 / 快速记录 → 保存为文章草稿（断网进入本地待同步草稿队列）
- 桌面小组件（访问/点赞/待审核/草稿/未读摘要 + 快速记录入口）、快捷方式、Quick Settings 一键暂停/恢复、常驻通知显示正在共享/已暂停、连接状态与最近同步时间
- 隐私：暂停全部共享（手动/15 分钟/1 小时/共享时段，跨重启保持）、仅位置模式、隐藏指定应用（显示为「已隐藏」）；暂停后停止上传位置/应用/媒体、停止画面共享并拒绝远程请求
- 此刻增强：正在播放媒体（通知使用权，可选）、屏幕开关/空闲、充电电量、网络类型、存储、今日屏幕时间、信号、步数（可选活动权限）、手动状态；手动状态可公开为「正在做」
- GeoFence 地点（到达/离开事件）、通知中心（WebSocket + 轮询，全部已读/跳转）、远程定位/截图确认

构建命令与旧版相同：`cd android/self-monitor-app && flutter build apk --release`。当前版本 `1.1.0+4`，产物在 `dist/self-monitor-v1.1.0.apk`。

## 隐私与说明

- 首页「此刻」只展示城市级位置和约 20km 范围，不公开精确坐标
- 普通留言提交后为待审核状态，站主审核后才公开；留言/提问接口需通过人机检测
- 留言和匿名提问默认使用免费的内置工作量证明（PoW）+ 蜜罐字段人机检测；可选用 Cloudflare Turnstile（免费）
- 点赞按 IP 哈希记录每日次数，不保存明文 IP
- 备份 zip 包含数据库内容（含设备令牌/站点设置）与照片/截图，请妥善保管下载的备份文件，不要上传到公开仓库- 公开页「此刻」只显示应用类别、城市级位置与正在播放/手动状态；精确包名、窗口、位置与健康细节只在控制台展示
- 手机端所有采集均可在 App 内显式暂停或关闭（仅位置/共享时段），暂停状态持久化并在通知/控制台/网站显示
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
