# 部署 Web 工作台

FastAPI 进程同时提供页面和接口，普通用户权限即可部署。页面也可以另外放到 GitHub Pages，由它调用这个后端，见下文。

```bash
git clone https://github.com/zhennan1/reflint.git && cd reflint
uv sync --frozen --no-dev --extra web
cp deploy/env.example .env && chmod 600 .env    # 按注释填写
deploy/autostart.sh
curl -I http://127.0.0.1:18766/
```

对外访问可以用 Cloudflare Tunnel，不需要公网 IP 和 nginx。已有隧道时，在 `~/.cloudflared/config.yml` 的 `ingress` 里、最后的 `http_status:404` 之前加一项，再添加 DNS 记录并重启 cloudflared：

```yaml
  - hostname: reflint.example.com
    service: http://127.0.0.1:18766
```

```bash
cloudflared tunnel route dns <隧道名> reflint.example.com
```

重启 cloudflared 时，同一隧道上的其他网站会中断几秒。

需要开机自启和异常退出后重启时，在 `crontab -e` 中加入：

```
*/10 * * * * /path/to/reflint/deploy/autostart.sh
```

## 把页面放到 GitHub Pages

GitHub Pages 只能放静态文件，核查仍由上面的后端完成。

1. 在后端的 `.env` 中设置 `REFLINT_CORS_ORIGINS=https://<用户名>.github.io`，然后重启服务。
2. 生成静态文件，提交到 `gh-pages` 分支的根目录：

   ```bash
   deploy/build-pages.sh https://reflint.example.com /tmp/reflint-pages
   ```

3. 在仓库 Settings → Pages 中选择从 `gh-pages` 分支发布。

修改 `src/reflint/static/` 后，后端和 `gh-pages` 都要更新。

## 注意

- 任务和报告只在进程内存中，重启后清空，只能用一个 worker。
- 启动脚本关闭了访问日志，不记录访问者地址。用于限制频率的地址只在内存中保留一小时左右。
- 校园网等环境下多人共用一个出口地址，集中试用前应调高 `REFLINT_REFS_PER_HOUR` 和 `REFLINT_MAX_ACTIVE_PER_IP`。
- 更新代码后运行 `uv sync --frozen --no-dev --extra web`，再用 `tmux kill-session -t reflintweb` 停止服务，最后运行 `deploy/autostart.sh`。
