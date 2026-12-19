<div align="center">

![quark-logo](img/icon.png)

# 夸克网盘自动转存（Fork / 魔改）

基于上游 [Cp0204/quark-auto-save](https://github.com/Cp0204/quark-auto-save) 的非官方改版。  
面向 **macOS Apple container** / Docker 一键脚本场景，增强 Cookie、Aria2、OpenList、通知与命名能力。

**不是官方仓库。** 通用问题请先查上游 [Wiki](https://github.com/Cp0204/quark-auto-save/wiki) / [Issues](https://github.com/Cp0204/quark-auto-save/issues)。

</div>

> [!IMPORTANT]
> - 上游协议：[AGPL-3.0](LICENSE)，本 Fork 同样以 AGPL-3.0 分发；保留版权与许可证，修改已在下方列出。详见 [NOTICE](NOTICE)。
> - 上传 / 分享前：勿提交真实 Cookie、WebUI 密码、推送密钥、Aria2 secret；只用仓库内示例 `quark_config.json`。
> - 建议公开仓库名与官方区分，例如 `fengma-quark-auto-save`。
> - **Mac 一键上传 GitHub（合规）**：`bash scripts/upload_github_mac.sh`
> - **删掉 GitHub 旧版、用当前代码重建**：`REPLACE=1 bash scripts/upload_github_mac.sh`  
> - **删掉 GitHub 旧版、改用当前目录这版**：`REPLACE=1 bash scripts/upload_github_mac.sh`

> [!CAUTION]
> 资源不会时刻更新，**严禁过高频率定时跑任务**，以免账号风控、加重夸克服务压力。

---

## 致谢与上游

| | |
| --- | --- |
| 上游项目 | [Cp0204/quark-auto-save](https://github.com/Cp0204/quark-auto-save) |
| 上游 Wiki | [插件 / 通知 / 正则 / 技巧](https://github.com/Cp0204/quark-auto-save/wiki) |
| 官方镜像 | `cp0204/quark-auto-save:latest` |
| 本 Fork 本地镜像 | `quark-auto-save:local`（由源码构建） |

原项目功能（签到、转存、正则整理、插件、推送等）仍适用；下文只强调 **本 Fork 差异** 与 **Mac 用法**。

---

## 本 Fork 改动

相对上游，主要增加 / 调整：

| 类别 | 内容 |
| --- | --- |
| Cookie | WebUI 扫码获取、粘贴校验；Cookie 失效定期检查并推送（可关） |
| 任务异常 | 分享失效/被删/转存失败立即推送（`TASK_INVALID_NOTIFY`）；恢复时提醒并自动继续 |
| Aria2 | 内置下载列表（筛选、全暂停/全续传、失败/完成重下）；开始/完成下载推送 |
| 媒体库 | 下载完成后可选刷新 Emby / Plex（需已配置对应插件） |
| OpenList | 插件由 `alist*` 更名为 `openlist*`；旧配置键启动时自动迁移；`PLUGIN_FLAGS=-alist` 仍兼容 |
| 命名 | 默认补齐 `$TV_PREFIX`；魔法变量 `{EE}` 两位集数（避免 `{E}` 误伤 `{EE}`） |
| Aria2 任务 | 默认 `auto_download=true`；待完成队列供 Web 进程轮询 |
| 部署 | 与上级目录 `auto_container_setup_macos_v0.1.sh` / `auto_docker_setup_macos_linux_v0.1.sh` 对接本地镜像 |

本地自检：

```bash
python3 _verify_local.py   # 期望输出 ALL PASSED
```

---

## macOS 使用（推荐）

目录结构（脚本与本仓库同级）：

```text
Docker/
├── auto_container_setup_macos_v0.1.sh
├── auto_docker_setup_macos_linux_v0.1.sh
├── README.md
└── quark-auto-save/          ← 本仓库
```

### 首次安装

```bash
cd /path/to/Docker          # 含脚本与 quark-auto-save/ 的目录
bash auto_container_setup_macos_v0.1.sh
```

菜单建议顺序：

1. 安装 **Aria2**（或已有本机 `~/.aria2`，RPC 端口 **6800**，勿填 AriaNg 的 6880）。
2. 安装 **Quark Auto Save**。  
   脚本会：已有 `quark-auto-save:local` → 直接用；否则对同级源码 `container build`；失败则回退官方镜像。
3. 浏览器打开：**http://localhost:5005**  
   账号密码与脚本「统一密码」一致。

更完整的脚本说明见上级 [../README.md](../README.md)。

### 更新魔改代码（已装过）

```bash
cd /path/to/Docker/quark-auto-save
container build --tag quark-auto-save:local --file Dockerfile .

cd ..
bash auto_container_setup_macos_v0.1.sh
# 菜单中「强制重装」Quark（仅「已运行则跳过」不会换上新镜像）
```

### 环境变量（可选）

| 变量 | 说明 |
| --- | --- |
| `QUARK_AUTO_SAVE_IMAGE` | 强制指定镜像 |
| `QUARK_AUTO_SAVE_SKIP_BUILD=1` | 跳过本地构建，用官方镜像 |
| `QUARK_AUTO_SAVE_SRC` | 指定源码路径 |
| `PLUGIN_FLAGS` | 如 `-emby,-aria2`；旧写法 `-alist` 等同 `-openlist` |

---

## Docker 手动部署（本 Fork 镜像）

先构建再运行（不要直接用官方镜像，否则没有魔改功能）：

```bash
cd quark-auto-save
docker build -t quark-auto-save:local .

docker run -d \
  --name quark-auto-save \
  -p 5005:5005 \
  -e WEBUI_USERNAME=admin \
  -e WEBUI_PASSWORD=admin123 \
  -v "$PWD/config":/app/config \
  -v "$PWD/media":/media \
  --restart unless-stopped \
  quark-auto-save:local
```

| 环境变量 | 默认 | 备注 |
| --- | --- | --- |
| `WEBUI_USERNAME` | `admin` | 管理账号 |
| `WEBUI_PASSWORD` | `admin123` | 管理密码 |
| `PORT` | `5005` | WebUI 端口 |
| `PLUGIN_FLAGS` | | 禁用插件，如 `-emby,-openlist` |
| `TASK_TIMEOUT` | `1800` | 任务超时（秒） |

---

## 配置提示（本 Fork）

- **推送开关**（`push_config`）：签到、Cookie 失效、任务失效立即提醒、Aria2 开始/完成、完成刷新媒体库；均可在 WebUI 勾选。
- **OpenList 插件**：`openlist` / `openlist_strm` / `openlist_strm_gen` / `openlist_sync`（API 与 Alist 系兼容；对接 [OpenList](https://github.com/OpenListTeam/OpenList)）。
- **Aria2**：`host_port` 填 `局域网IP:6800` + `secret`；完成通知依赖 Web 服务进程内轮询。
- **魔法命名**：表达式填 `$TV_PREFIX`、替换留空 → 如 `01_4K.mkv` → `S01E01 - 01_4K.mkv`。

通用正则、通知渠道、插件字段等仍以上游 Wiki 为准：

- [正则处理](https://github.com/Cp0204/quark-auto-save/wiki/正则处理教程)
- [魔法匹配](https://github.com/Cp0204/quark-auto-save/wiki/魔法匹配和魔法变量)
- [插件配置](https://github.com/Cp0204/quark-auto-save/wiki/插件配置)
- [通知推送](https://github.com/Cp0204/quark-auto-save/wiki/通知推送服务配置)

---

## 声明

本项目（含上游与本 Fork）为个人兴趣开发，用于提升网盘使用效率；无破解，仅封装公开/已有 API。使用者自行承担账号与合规风险。开源供学习交流，禁止用于非法用途。

打赏请支持**上游作者**：[Cp0204/quark-auto-save](https://github.com/Cp0204/quark-auto-save) README 中的打赏信息。

## LICENSE

基于 [AGPL-3.0](LICENSE)：

1. 分发衍生作品须以 AGPL-3.0 开源。  
2. 以本项目提供网络服务时，须向用户提供修改后源码的获取方式。  
3. 保留原版权与许可证，并标注本 Fork 的修改说明（见上文「本 Fork 改动」）。
