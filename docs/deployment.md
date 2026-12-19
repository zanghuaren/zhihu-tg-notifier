# 部署、升级与恢复

同一个 Telegram 机器人和数据库只运行一个实例。使用 Python 3.12 或 3.13，并确保 SQLite 提供 JSON 函数及 `RETURNING` 支持。默认数据目录为启动目录下的 `data/`。首次打开数据库会初始化或升级到版本 1，保留已有用户、订阅和去重记录。

## Docker Compose

新部署按 [README](../README.md) 启动。镜像以 UID 1000 运行，默认将 `/app/data` 存到命名卷。使用 `docker compose logs --tail=50 zhihu-bot` 查看启动日志。升级请保留原 Compose 项目名及卷，勿使用 `docker compose down -v`。

**原先使用宿主机 `./data` 的部署**请先备份数据库，确认 UID 1000 对目录、数据库及其 WAL 文件拥有读写权限。确认这是专用目录后再调整所有者。每次操作都载入覆盖文件，保持原挂载。

```bash
docker compose -f compose.yaml -f deploy/compose.bind.yaml config --quiet
docker compose -f compose.yaml -f deploy/compose.bind.yaml up -d --build
docker compose -f compose.yaml -f deploy/compose.bind.yaml logs --tail=50 zhihu-bot
```

如果现有数据属于 systemd 服务账号，请先停止该服务，并为容器单独准备一份数据库备份，避免两边同时写入同一份数据。

## systemd 首次部署

以下命令适用于使用 systemd 的 Linux 主机。将源码放在 `/opt/zhihu-tg-notifier`，由管理员管理源码与虚拟环境。服务用户只需读执行权限以及数据目录的写权限。已有配置或服务时请先阅读下一节。

```bash
cd /opt/zhihu-tg-notifier
getent passwd zhihu >/dev/null || sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin zhihu
sudo install -d -o zhihu -g zhihu -m 0700 data
sudo install -o root -g zhihu -m 0640 .env.example .env
sudoedit .env
sudo python3 -m venv .venv
sudo .venv/bin/python -m pip install -c constraints.txt .
sudo install -m 0644 deploy/zhihu-bot.service.example /etc/systemd/system/zhihu-bot.service
sudo systemctl daemon-reload
sudo systemctl enable --now zhihu-bot.service
sudo systemctl status zhihu-bot.service
sudo journalctl -u zhihu-bot.service -n 50 --no-pager
```

填写 `ZHIHU_TG_BOT_TOKEN` 后再启动。更改数据目录时同步调整模板中的 `ReadWritePaths`。若服务无法启动，请检查路径、服务用户权限、Python 版本以及环境变量。日志中的订阅数可用于确认服务读取了预期数据库。

## 备份和升级

1. 记录当前版本、配置位置和数据目录。先在独立环境测试新版本。升级前停止旧实例并保留其程序与虚拟环境。
2. 使用 SQLite 备份接口为数据创建一致快照。以下示例从宿主机的数据目录读取。容器部署可在相同卷挂载的临时容器内运行，并把快照保存到卷外的私有备份目录。
3. 以新版本和原数据目录启动。核对账号数量、订阅数量、待发消息和首次巡检日志。已暂停用户仍需按暂停原因恢复。

```bash
umask 077
python3 - <<'PY'
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

source = Path("data/subscriptions.db").resolve(strict=True)
backup = Path.home() / f"subscriptions-{datetime.now():%Y%m%d-%H%M%S-%f}.db"
with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
    with closing(sqlite3.connect(backup)) as snapshot:
        db.backup(snapshot)
        assert snapshot.execute("PRAGMA integrity_check").fetchone() == ("ok",)
print(backup)
PY
```

备份含明文会话和代理信息。请单独保存 `.env` 和 CLI 会话文件。不要在服务运行时单独复制主数据库文件，最近的事务可能还在 WAL 中。

## 回滚

停止新实例，将当前数据目录完整移到独立的保留位置。在空目录中恢复升级前的快照为 `subscriptions.db`，收紧文件权限并核对所有者。恢复旧程序和配置后再启动。避免混用不同快照的数据库、WAL 与 SHM 文件。回滚会丢失快照之后的本地变更，可能重复发送此期间已经送达的消息。
