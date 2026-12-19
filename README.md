# cxm.qzz.io 站点维护说明

站点是纯静态页面，放在香橙派 `/var/www/html/`，由 nginx 80 端口提供；`/monitor/` 是私密控制台，首页不直接展示监测内容。

## 文件结构

```
/var/www/html/
├── index.html                 首页（卡片式）
├── assets/
│   ├── style.css              首页样式（含响应式与卡片动画）
│   ├── vendor/                Leaflet 1.9.4（本地文件，不用 CDN）
│   └── cert/
│       ├── ncre-redacted.jpg  NCRE 三级证书（已脱敏）
│       ├── wechat-pay.jpg     微信收款码
│       └── telegram-qr.png    Telegram 二维码
├── monitor/index.html         私密控制台（输入 viewer token，noindex）
├── robots.txt
└── README.md                  本文件
```

本地开发备份目录：`/home/cui/home-monitor/site/`（在本机，不是服务器上）。

## 修改首页

- 首页卡片由后端 `GET /api/v1/public/site` 动态返回，不再写死在 HTML；控制台「卡片管理」可新增、编辑、排序、隐藏、删除卡片
- 卡片类型：介绍 / 此刻 / 个人资料 / 匿名提问 / 留言板 / 公开问答 / 文章列表 / 照片墙 / 纯文本
- 「文章」卡片：控制台「文章管理」可写文章（Markdown 子集）；文章页底部用 giscus 加载 GitHub Discussions 评论（需要仓库 `MCdianhei/cxm.qzz.io` 开启 Discussions 并安装 giscus App，后端自动读取分类）
- 留言板也接入 giscus（term=`guestbook`）；普通留言提交后为待审核状态，需在控制台「留言审核」点击「通过展示」才公开（可回复/隐藏/删除）
- 照片墙每张照片点开放大时也会加载 giscus 评论（term=`photo-<id>`）；文章评论 term=`post-<slug>`
- 控制台顶部导航：设备 / 历史轨迹 / 电量 / 留言审核 / 卡片 / 信息栏 / 文章 / 照片墙
- 电脑端（≥1040px）为三栏：左侧导航、中间卡片、右侧信息栏；信息栏内容在控制台「信息栏」可编辑（名称/副标题/简介/链接/文章标题）。点击文章或照片时，右侧栏切换为文章/照片查看并挤掉信息栏，返回后恢复
- 手机/窄屏：点击文章或照片进入全屏页面查看（不再是居中弹窗）
- 照片网格加载 `/photos/<id>/thumb` 缩略图，点击后才加载原图；上传时同时生成缩略图；旧照片已补缩略图
- 照片支持相册（album）：控制台「照片墙」上传/编辑时可填相册名；「卡片管理」里照片墙类型可填“展示相册”（留空展示全部）并有按钮直接跳到照片墙管理
- Logo 为纯矢量 SVG：`assets/logo.svg`（跨旗条纹爱心+深蓝描边），favicon 与其一致
- 「照片」卡片：控制台「照片墙」上传图片（浏览器自动压缩到最长边 1600px，存后端 `data/photos/`，公开展示并支持点击放大）
- Git 仓库：源码已推送到 `https://github.com/MCdianhei/cxm.qzz.io`（不含 `.env`、令牌和密码）
- 导航：电脑端左侧边栏，手机端底部导航栏；不支持滑动切换；页脚没有控制台入口，直接访问 `/monitor/`
- 「提问」提交到匿名提问接口（站主在控制台回复，可勾选公开到「问答」卡片）；「留言」公开显示最新 20 条（含站主回复），提交带 12 秒频率限制
- 新留言/新提问会通过香橙派 `~/.malikclaw/config.json` 里的 Telegram Bot 配置直推 Telegram（不经过大模型）
- 社交信息、生日、证书入口、二维码都在 `data-index="2"` 这张卡片里
- 点击证书或二维码会用页面内弹窗放大显示
- 替换图片放到 `assets/cert/`，保持同名或同步改 HTML 里的路径
- **不要上传原始证书 PDF 或未脱敏图片**；证书图片保留证书编号，已遮挡头像、姓名、身份证号、准考证号、二维码和校验码

## 「此刻」卡片数据

数据来自后端公开接口（无鉴权，仅这些字段）：

```
GET https://api.cxm.qzz.io/api/v1/public/summary
```

返回：`province`、`city`、`approx_lat`、`approx_lon`（0.1° 取整）、`radius_km`、`altitude`、`phone_battery`、`phone_charging`、`phone_app`、`pc_app` 等。

- 后端代码：香橙派 `/home/cui/home-monitor/backend/app/main.py`
- 重启后端：`sudo systemctl restart monitor-backend`
- 城市名由后端逆地理编码（BigDataCloud 主、Nominatim 备，缓存 12 小时）
- 地图用 Leaflet + 高德瓦片，前端做了 WGS84→GCJ-02 转换；地图尺寸和卡片布局在 `index.html` / `assets/style.css`

## 留言与提问接口

- 留言：`POST /api/v1/public/messages`（`name` 可选、`content`），列表 `GET /api/v1/public/messages?limit=20`
- 匿名提问：`POST /api/v1/public/questions`（`content`），不公开展示；站主用 `cd ~/home-monitor/backend && .venv/bin/python ctl.py questions` 查看，`del-question ID` / `del-message ID` 删除
- 数据存在后端 SQLite 的 `messages` / `questions` 表

## 私密控制台

- 地址：`https://cxm.qzz.io/monitor/`
- 使用**密码登录**（密码以 PBKDF2 哈希存在香橙派 `~/home-monitor/backend/.env` 的 `MONITOR_CONSOLE_PASSWORD_HASH`）；登录后为管理员会话（7 天有效，存浏览器 localStorage）
- 管理员会话可查看设备、管理留言/提问；`MONITOR_ADMIN_TOKEN` / `MONITOR_VIEWER_TOKEN` 仍供 CLI 和女友 App 使用
- `robots.txt` 和页面 meta 已禁止收录
- 底部「历史轨迹」支持 24 小时 / 3 天 / 7 天，地图上显示轨迹折线、最新点（绿点）和最近 8 条坐标
- 「电量统计」折线图支持 24 小时 / 3 天 / 7 天，显示最新/最高/最低电量与充电中标记；接口 `/api/v1/admin/devices/<id>/battery?hours=24`
- 控制台「留言与提问」可回复/删除留言、回复匿名提问并设为公开；「卡片管理」可编辑首页各卡片内容（密码登录后可用）

## nginx 与权限

- 站点配置：`/etc/nginx/sites-available/default`
- 修改 nginx 后：`sudo nginx -t && sudo systemctl reload nginx`
- 静态文件属主 `www-data:www-data`，权限 `u=rwX,g=rX,o=rX`
- 页面 CSS/JS 在服务器端设置 7 天缓存；改样式后浏览器不更新就强制刷新（Ctrl+F5）
- 配色为粉/蓝/白；favicon 为跨旗配色 `/assets/favicon.svg`；控制台密码登录不变
- 多语言：英文站为 `https://cxm.qzz.io/en/`（同一站点，前端按路径 `/en/` 识别语言；右上角语言切换器在 `/` 与 `/en/` 之间切换，接口传 `lang=en`）；界面文案由前端 `T(zh,en)` 字典切换，内容翻译走 Cloudflare Workers AI 并缓存在 SQLite `translations` 表（支持标准 API Token（`.env` 的 `MONITOR_CF_AI_TOKEN`，Bearer）或 Global API Key + Cloudflare 账号邮箱（`MONITOR_CF_API_KEY` + `MONITOR_CF_AUTH_EMAIL`，旧版 X-Auth-Email/X-Auth-Key）；模型可用 `MONITOR_CF_AI_MODEL` 覆盖）；文章详情在英文站显示 “Show the translation / Show the original” 切换条并标注 Translated by Cloudflare Workers AI；短内容/卡片自动按请求翻译并缓存；没有 token 时自动回退原文
- `/en/` 由 nginx 直接返回同一份 `index.html`；不再使用 en 子域名
- 访问统计：Cloudflare Web Analytics（首页 `<head>` 里的 `beacon.min.js`，site_tag `08d5ab1339c940bd853982470f6863eb`）；介绍卡片展示近 7 天访问折线图，后端 `/api/v1/public/visits` 通过 Cloudflare GraphQL 读取（token 在香橙派 `.env` 的 `MONITOR_CF_API_TOKEN`，缓存 10 分钟）
- 关于卡片右上角点赞：`GET/POST /api/v1/public/likes`，每 IP 每天限 20 次，匿名哈希记录 IP；带点赞动效与总数
- 此刻卡片显示香橙派状态：`GET /api/v1/public/server-status`（运行时长、CPU 温度、负载、内存、磁盘，缓存 5 秒）
- 根域名 `cxm.qzz.io` 目前由 DDNS 的 IPv6 直连回源，偶尔可能 522/超时；可在 Cloudflare Tunnel 增加 `cxm.qzz.io` → `http://localhost:80` 彻底稳定

## 同步修改

在香橙派上直接改 `/var/www/html/` 即可；若改了本机 `/home/cui/home-monitor/site/`，再同步过去：

```bash
scp -r /home/cui/home-monitor/site/. cui@192.168.0.100:/tmp/site-new/
ssh cui@192.168.0.100 'sudo cp -r /tmp/site-new/. /var/www/html/ && sudo chown -R www-data:www-data /var/www/html'
```

## License

- Code in this repository is released under the **MIT License** (see [LICENSE](LICENSE)).
- Unless otherwise stated, personal content remains © 2026 MCdianhei and is **not** covered by the MIT License, including but not limited to: articles, photos, certificate image, payment QR codes, and other personal images/works.
- Third-party dependencies (such as Leaflet) keep their own licenses; Leaflet is BSD-2-Clause.
