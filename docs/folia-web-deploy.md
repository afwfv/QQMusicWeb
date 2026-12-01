# folia Web 版部署（服务器 192.168.2.3）

folia-major 自带 Web 构建，部署后即可在浏览器使用它的完整界面，音源后端指向本项目原生实现。

## 访问

| 地址 | 说明 |
|---|---|
| `http://192.168.2.3:8771` | **folia Web 版**（它的真界面） |
| `http://192.168.2.3:3001` | 原生后端（App musicu 协议，folia 的 `/api/qq` 指向这里） |
| `http://192.168.2.3:8770` | 本项目自带的简化网页版 |

## 结构

```
/opt/folia            folia-major 源码（逐文件抓取，含 sources/）
/opt/folia/dist       vite build 产物（34MB）
/opt/folia/.env.production   VITE_QQ_API_BASE=/api/qq
/etc/nginx/conf.d/folia.conf  :8771 静态站 + /api/qq 反代 3001
```

nginx 关键段：

```nginx
location /api/qq/ {
    proxy_pass http://127.0.0.1:3001/;   # 剥前缀，转给原生后端
}
location / { try_files $uri $uri/ /index.html; }
```

## 构建（务必限制内存）

这台机器 **4GB 内存且无 swap**，直接 `vite build` 会 OOM 把整机拖死（曾发生过一次重启）。
必须用 cgroup 限制，并在构建期间停掉两个常驻服务：

```bash
systemctl stop qqweb qqnative
cd /opt/folia && rm -rf dist
systemd-run --scope --collect -p MemoryMax=2800M -p MemorySwapMax=0 \
  -- env NODE_OPTIONS=--max-old-space-size=2200 npx vite build
systemctl start qqweb qqnative
```

## 三个必踩的坑

1. **`sources/` 目录不能漏**。Web 构建的 `virtual:folia-web-sources` 从
   `sources/<id>/core` 取音源实现；缺了它构建照样成功，但**一个音源都不注册**，
   界面上就只剩"还没有启用在线音源"，设置里也找不到「音源」页。
2. **`VITE_QQ_API_BASE` 必须在构建时编进去**。走 `.env.production` 写
   `VITE_QQ_API_BASE=/api/qq`；用命令行 `env VAR=...` 可能不生效。
   验证方法：`grep -ro 'api/qq' /opt/folia/dist | wc -l` 应为非 0。
3. **依赖装法**：`npm ci --ignore-scripts`。不加 `--ignore-scripts` 会去下 Electron
   二进制（对 Web 无用且极大）；不加 lockfile 会出现 vite8 peer 冲突。

## 首次使用

1. 打开 :8771，关闭「版本更新」弹窗
2. 引导向导点「下一步 / 就这样」；遇到 `按住 Ctrl + G` 时**按住 Ctrl+G 约 9 秒**
3. 底部「连接在线平台」→ 选 **QQ音乐** → 登录 → 扫码
4. 扫码接口走 `/api/qq/login/qr/*` → 原生 `CreateQRCode(ct=23)` + MQTT5 订阅 + Login 换票

## 已知

- 酷狗显示「Web 端未配置 API」（需要 `VITE_KUGOU_API_BASE`），网易云未配置属正常
- folia 认 `runtime-config.js` 只用于 Navidrome，QQ 音源读的是编译期变量
- 非官方构建会在「帮助」里提示，可忽略
