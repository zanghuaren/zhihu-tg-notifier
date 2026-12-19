# 知乎动态订阅 · Zhihu TG Notifier

[![CI](https://github.com/zanghuaren/zhihu-tg-notifier/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/zanghuaren/zhihu-tg-notifier/actions/workflows/ci.yml)
[Python 3.12 / 3.13](pyproject.toml) · [Docker Compose](compose.yaml) · [部署与备份](docs/deployment.md) · [MIT](LICENSE)

自托管 Telegram 机器人，把你关注的知乎作者的新回答、文章和想法发到私聊。每位用户独立管理账号、代理和订阅，可以按作者选择「仅原创」或「全动态」。

主要功能示例：
<p align="center">
  <img width="43.86%" src="https://github.com/user-attachments/assets/8c8cdb39-c799-4c27-836c-53e780c747bb" /><img width="41.14%" src="https://github.com/user-attachments/assets/6ff9a5a0-7cf0-4a37-b20f-28dd547296d7" />
</p>

<p align="center">
  <img width="85%" src="https://github.com/user-attachments/assets/56eb9f60-41fd-4061-9c60-367c1a8335a8" />
</p>



## 开始使用

1. 向 [@BotFather](https://t.me/BotFather) 申请 Bot Token，在可信主机上安装机器人。每个 Token 和数据库只运行一个实例。
2. 启动后私聊机器人，发送 `/start`，再用 `/proxy` 配置个人代理。
3. 用 `/login` 登录，然后发送 `/sub` 和作者主页链接。首次添加只记录基准，后续巡检才推送新动态。

**隐私提示**　服务端会保存账号会话、代理信息和待发送的内容。仅在信任的实例上登录，保护 `.env`、数据卷和备份。详见[安全说明](SECURITY.md)。

### Docker Compose

```bash
git clone https://github.com/zanghuaren/zhihu-tg-notifier.git
cd zhihu-tg-notifier
test -e .env || install -m 600 .env.example .env
# 编辑 .env 填写 ZHIHU_TG_BOT_TOKEN，再执行以下命令
docker compose up -d --build
docker compose logs --tail=50 zhihu-bot
```

默认使用命名卷存储数据。如果之前绑定了宿主机 `./data`，请先阅读[升级与备份](docs/deployment.md)，避免意外接入空数据库。

### Python 安装

从仓库根目录执行，使用 Python 3.12 或 3.13。

```bash
# 在仓库根目录执行
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -c constraints.txt .

test -e .env || install -m 600 .env.example .env
# 编辑 .env，填入 ZHIHU_TG_BOT_TOKEN（如服务器无法直连 Telegram，可同时设置 ZHIHU_TG_PROXY_URL）

zhihu-bot
```

### 使用 systemd 部署

按[部署手册](docs/deployment.md)创建服务账号、准备数据目录、安装服务并检查运行日志。[服务模板](deploy/zhihu-bot.service.example)默认安装目录为 `/opt/zhihu-tg-notifier`。

## 常用指令

| 指令 | 用途 |
| --- | --- |
| `/start` | 显示当前账号和订阅状态 |
| `/proxy` | 配置、检测或清除个人代理 |
| `/login` | 登录、验证或退出账号 |
| `/sub` | 添加订阅、切换模式、暂停、恢复或手动巡检 |

个人代理支持 HTTP、HTTPS、SOCKS5 和 SOCKS5H。Telegram 连接代理由服务端单独配置。命令行工具可通过 `zhihu-cli --help` 和 `zhihu-protocol --help` 查看。

## 投递与恢复

- 每个用户的手动巡检和后台巡检依次执行。多个用户可以并行巡检。对同一作者的订阅按用户分别请求，用户数增加时请相应调长轮询间隔。
- 新订阅以首次获取的动态为基准。后续轮询每页 20 条，每次最多 25 页。分页中断、游标异常或超出上限时会保留旧进度并记录失败。持续超限需要维护者检查历史积压。
- 每批待发动态先保存到 SQLite。Telegram 确认后逐条删除待发记录并登记去重，整批完成后更新订阅时间。服务重启会在下次巡检时先处理剩余消息。取消订阅会删除相关待发记录。
- 用户解除 Telegram 屏蔽后，可用“立即巡检”恢复。登录失效或需要人工验证时，请先通过 `/login` 验证或重新登录。若 Telegram 已接收消息但确认响应丢失，后续重试仍可能重复发送。

## 架构概览

```mermaid
flowchart LR
    TG["Telegram 用户"] <--> Bot["ZhihuTelegramBot (src/zhihu_bot/bot)"]
    Bot <--> Store["SubscriptionStorage (SQLite WAL)"]
    Bot <--> Monitor["ActivityMonitor"]
    Monitor <--> Store
    Monitor --> Sender["TelegramSender"] --> TG
    Monitor <--> ClientMgr["UserClientManager (per-user lock & proxy)"]
    ClientMgr <--> Client["ZhihuClient / ZhihuTransport"]
    Client --> Proto["zhihu_protocol"]
    Client -->|"User Proxy (mandatory)"| Zhihu["api.zhihu.com"]
```

## 配置项

环境变量优先于 `.env`。普通安装从启动工作目录读取 `.env`，可编辑安装从仓库根目录读取。

| 变量名 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `ZHIHU_TG_BOT_TOKEN` | 是 | - | Telegram Bot Token |
| `ZHIHU_TG_PROXY_URL` | 否 | - | 访问 Telegram API 的代理（回退读取 `HTTPS_PROXY` / `ALL_PROXY`） |
| `ZHIHU_DATA_DIR` | 否 | `./data` | `subscriptions.db` 与 `cli_session.json` 存储目录 |
| `ZHIHU_POLL_INTERVAL` | 否 | `180` | 全局轮询间隔（秒，最小 `30`） |
| `ZHIHU_MAX_SUBS_PER_USER` | 否 | `30` | 单用户订阅上限（最小 `1`） |
| `ZHIHU_MAX_POLL_CONCURRENCY` | 否 | `3` | 全局并发巡检上限（最小 `1`） |
| `ZHIHU_MANUAL_POLL_COOLDOWN` | 否 | `30` | 手动巡检冷却时间（秒，最小 `5`） |
| `ZHIHU_ALLOW_PRIVATE_PROXY` | 否 | `false` | 是否允许本机/内网代理（仅本地调试用，生产请保持 `false`） |
| `ZHIHU_LOG_LEVEL` | 否 | `INFO` | 日志级别（`DEBUG` / `INFO` / `WARNING` / `ERROR` / `CRITICAL`） |

## 常见问题

**第一次订阅没有推送？** 首次添加时建立基准。若作者刚刚发布了内容，请考虑 45 秒的账号缓存和轮询间隔。

**手动巡检仍然提示暂停？** 手动巡检只恢复 Telegram 不可达导致的暂停。需要人工验证时，先完成验证，再通过 `/login` 检查状态。

**重启后订阅消失？** 核对 `ZHIHU_DATA_DIR`、Compose 项目名和挂载的卷。请勿删除原卷。参见[恢复说明](docs/deployment.md)。

## 开发与测试

```bash
python -m pip install -c constraints.txt -e ".[dev]"
ruff check src tests
ruff format --check src tests
mypy
pytest
```

## 安全与合规声明

- 本项目仅用于技术研究、个人学习与自托管信息订阅，请使用者自行遵守所在地区法律法规及目标平台服务条款。
- 请勿提交 `.env`、`data/`、`*.db` 等运行时敏感文件。
- 遇到人机图形验证时项目会自动停止请求，不提供任何绕过验证码的功能。
- 安全问题与凭据保护规范见 [SECURITY.md](SECURITY.md)。

## 开源协议

基于 [MIT License](LICENSE) 开源。
