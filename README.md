# cxm.qzz.io

MCdianhei 的个人网站源码（前端静态页面 + 后端 API）。

线上地址：https://cxm.qzz.io/

## 目录

```
.
├── index.html          首页（卡片式，数据来自后端 /api/v1/public/site）
├── assets/             样式、图标、证书/二维码图片、本地 Leaflet
├── monitor/            私密控制台页面（密码登录，后端鉴权）
├── robots.txt
└── backend/            后端源码（FastAPI + SQLite）
    ├── app/main.py
    ├── ctl.py
    ├── provision.py
    └── requirements.txt
```

## 说明

- 网站部署在香橙派的 nginx 上，`/var/www/html` 对应本仓库的前端文件。
- 后端运行在香橙派 `8000` 端口，公网通过 Cloudflare Tunnel 暴露为 `https://api.cxm.qzz.io`。
- 控制台、设备令牌、管理员令牌等敏感信息只保存在服务器 `.env` 中，**不在本仓库内**；`.env` 已在 `.gitignore` 中排除。
- 首页内容（卡片、文章、照片、留言、问答）由后端 SQLite 管理，通过 `/monitor/` 控制台维护。
- 文章评论使用 giscus（GitHub Discussions）：仓库需开启 Discussions 并安装 giscus App，后端 `/api/v1/public/comments-config` 会自动读取可用分类。
- 访问统计使用 Cloudflare Web Analytics。

## 本地预览

前端是纯静态文件，可直接用任意静态服务器预览；API 地址在 `index.html` 和 `monitor/index.html` 中指向 `https://api.cxm.qzz.io`。
