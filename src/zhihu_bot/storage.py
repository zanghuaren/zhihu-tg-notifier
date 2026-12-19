from __future__ import annotations

import json
import os
import sqlite3
import time
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path

from .parser import EventCategory, FeedEvent, SubscriptionMode
from .zhihu_client import ZhihuSession


@dataclass(slots=True)
class UserRecord:
    tg_user_id: int
    chat_id: int
    proxy_url: str
    session: ZhihuSession
    paused_reason: str
    last_poll_at: int
    created_at: int
    updated_at: int


@dataclass(slots=True)
class Subscription:
    tg_user_id: int
    member_id: str
    url_token: str
    name: str
    headline: str
    follower_count: int
    mode: SubscriptionMode
    enabled: bool
    last_activity_at: int
    last_checked_at: int
    created_at: int


class UserSessionStore:
    """SQLite-backed SessionStoreProtocol adapter isolated to a single Telegram user."""

    def __init__(self, storage: SubscriptionStorage, tg_user_id: int) -> None:
        self._storage = storage
        self.tg_user_id = tg_user_id

    def load(self) -> ZhihuSession:
        return self._storage.ensure_user(self.tg_user_id).session

    def save(self, session: ZhihuSession) -> None:
        self._storage.save_user_session(self.tg_user_id, session)


TELEGRAM_UNREACHABLE = "Telegram 会话不可达"


class SubscriptionStorage:
    """Multi-tenant SQLite storage for per-user Zhihu sessions, subscriptions, watermarks, and target dedup."""

    MAX_SEEN_PER_MEMBER = 2000
    KEEP_SEEN_PER_MEMBER = 1200

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.db_path.exists():
            self.db_path.chmod(0o600)
        else:
            self.db_path.touch(mode=0o600, exist_ok=False)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        try:
            self._init_schema()
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        self._conn.close()

    def _init_schema(self) -> None:
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._conn.execute("PRAGMA busy_timeout=5000;")
        version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if version > 1:
            raise RuntimeError(f"数据库版本 {version} 高于当前程序支持的版本 1")
        if version == 0:
            # Version 0 covers both empty databases and the original unversioned schema.
            with self._conn:
                self._conn.executescript(
                    """
                    BEGIN IMMEDIATE;

                    CREATE TABLE IF NOT EXISTS users (
                        tg_user_id INTEGER PRIMARY KEY,
                        chat_id INTEGER NOT NULL,
                        proxy_url TEXT NOT NULL DEFAULT '',
                        session_json TEXT NOT NULL,
                        paused_reason TEXT NOT NULL DEFAULT '',
                        last_poll_at INTEGER NOT NULL DEFAULT 0,
                        created_at INTEGER NOT NULL,
                        updated_at INTEGER NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS subscriptions (
                        tg_user_id INTEGER NOT NULL,
                        member_id TEXT NOT NULL,
                        url_token TEXT NOT NULL,
                        name TEXT NOT NULL,
                        headline TEXT NOT NULL DEFAULT '',
                        follower_count INTEGER NOT NULL DEFAULT 0,
                        mode TEXT NOT NULL DEFAULT 'origin',
                        enabled INTEGER NOT NULL DEFAULT 1,
                        last_activity_at INTEGER NOT NULL DEFAULT 0,
                        last_checked_at INTEGER NOT NULL DEFAULT 0,
                        created_at INTEGER NOT NULL,
                        PRIMARY KEY (tg_user_id, member_id),
                        FOREIGN KEY (tg_user_id) REFERENCES users(tg_user_id) ON DELETE CASCADE
                    );

                    CREATE INDEX IF NOT EXISTS idx_subscriptions_enabled_member
                    ON subscriptions(enabled, member_id);

                    CREATE TABLE IF NOT EXISTS seen_targets (
                        tg_user_id INTEGER NOT NULL,
                        member_id TEXT NOT NULL,
                        target_key TEXT NOT NULL,
                        first_seen_at INTEGER NOT NULL,
                        PRIMARY KEY (tg_user_id, member_id, target_key),
                        FOREIGN KEY (tg_user_id, member_id)
                            REFERENCES subscriptions(tg_user_id, member_id) ON DELETE CASCADE
                    );

                    CREATE INDEX IF NOT EXISTS idx_seen_targets_user_member_time
                    ON seen_targets(tg_user_id, member_id, first_seen_at DESC);

                    CREATE TABLE IF NOT EXISTS pending_deliveries (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        tg_user_id INTEGER NOT NULL,
                        member_id TEXT NOT NULL,
                        target_key TEXT NOT NULL,
                        event_json TEXT NOT NULL,
                        watermark INTEGER NOT NULL,
                        UNIQUE(tg_user_id, member_id, target_key),
                        FOREIGN KEY (tg_user_id, member_id)
                            REFERENCES subscriptions(tg_user_id, member_id) ON DELETE CASCADE
                    );
                    PRAGMA user_version = 1;
                    COMMIT;
                    """
                )
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(f"{self.db_path}{suffix}")
            if candidate.exists():
                os.chmod(candidate, 0o600)

    @staticmethod
    def _row_to_user(row: sqlite3.Row) -> UserRecord:
        return UserRecord(
            tg_user_id=int(row["tg_user_id"]),
            chat_id=int(row["chat_id"]),
            proxy_url=str(row["proxy_url"] or ""),
            session=ZhihuSession.from_json(str(row["session_json"])),
            paused_reason=str(row["paused_reason"] or ""),
            last_poll_at=int(row["last_poll_at"] or 0),
            created_at=int(row["created_at"] or 0),
            updated_at=int(row["updated_at"] or 0),
        )

    @staticmethod
    def _row_to_sub(row: sqlite3.Row) -> Subscription:
        raw_mode = str(row["mode"] or "origin")
        mode = (
            SubscriptionMode.ALL
            if raw_mode == SubscriptionMode.ALL.value
            else SubscriptionMode.ORIGIN
        )
        return Subscription(
            tg_user_id=int(row["tg_user_id"]),
            member_id=str(row["member_id"]),
            url_token=str(row["url_token"]),
            name=str(row["name"]),
            headline=str(row["headline"] or ""),
            follower_count=int(row["follower_count"] or 0),
            mode=mode,
            enabled=bool(row["enabled"]),
            last_activity_at=int(row["last_activity_at"] or 0),
            last_checked_at=int(row["last_checked_at"] or 0),
            created_at=int(row["created_at"] or 0),
        )

    # -------------------- User & Session Operations --------------------

    def user_session_store(self, tg_user_id: int) -> UserSessionStore:
        return UserSessionStore(self, tg_user_id)

    def get_user(self, tg_user_id: int) -> UserRecord | None:
        row = self._conn.execute(
            "SELECT * FROM users WHERE tg_user_id = ?",
            (tg_user_id,),
        ).fetchone()
        return self._row_to_user(row) if row else None

    def list_users(self) -> list[UserRecord]:
        rows = self._conn.execute("SELECT * FROM users ORDER BY created_at ASC").fetchall()
        return [self._row_to_user(r) for r in rows]

    def ensure_user(self, tg_user_id: int, chat_id: int | None = None) -> UserRecord:
        existing = self.get_user(tg_user_id)
        now = int(time.time())
        if existing is None:
            resolved_chat_id = chat_id if chat_id is not None else tg_user_id
            session = ZhihuSession.new_for_user(seed_key=tg_user_id)
            with self._conn:
                self._conn.execute(
                    """
                    INSERT OR IGNORE INTO users(
                        tg_user_id, chat_id, proxy_url, session_json, paused_reason,
                        last_poll_at, created_at, updated_at
                    ) VALUES (?, ?, '', ?, '', 0, ?, ?)
                    """,
                    (tg_user_id, resolved_chat_id, session.to_json(), now, now),
                )
            created = self.get_user(tg_user_id)
            assert created is not None
            return created

        if chat_id is not None and existing.chat_id != chat_id:
            with self._conn:
                self._conn.execute(
                    "UPDATE users SET chat_id = ?, updated_at = ? WHERE tg_user_id = ?",
                    (chat_id, now, tg_user_id),
                )
            existing.chat_id = chat_id
            existing.updated_at = now
        return existing

    def save_user_session(
        self,
        tg_user_id: int,
        session: ZhihuSession,
        *,
        chat_id: int | None = None,
    ) -> None:
        now = int(time.time())
        session_json = session.to_json()
        resolved_chat_id = chat_id if chat_id is not None else tg_user_id
        if chat_id is not None:
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO users(
                        tg_user_id, chat_id, proxy_url, session_json, paused_reason,
                        last_poll_at, created_at, updated_at
                    ) VALUES (?, ?, '', ?, '', 0, ?, ?)
                    ON CONFLICT(tg_user_id) DO UPDATE SET
                        chat_id = excluded.chat_id,
                        session_json = excluded.session_json,
                        updated_at = excluded.updated_at
                    """,
                    (tg_user_id, resolved_chat_id, session_json, now, now),
                )
        else:
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO users(
                        tg_user_id, chat_id, proxy_url, session_json, paused_reason,
                        last_poll_at, created_at, updated_at
                    ) VALUES (?, ?, '', ?, '', 0, ?, ?)
                    ON CONFLICT(tg_user_id) DO UPDATE SET
                        session_json = excluded.session_json,
                        updated_at = excluded.updated_at
                    """,
                    (tg_user_id, resolved_chat_id, session_json, now, now),
                )

    def get_user_proxy(self, tg_user_id: int) -> str:
        row = self._conn.execute(
            "SELECT proxy_url FROM users WHERE tg_user_id = ?",
            (tg_user_id,),
        ).fetchone()
        return str(row["proxy_url"] or "") if row else ""

    def set_user_proxy(self, tg_user_id: int, proxy_url: str) -> UserRecord:
        now = int(time.time())
        self.ensure_user(tg_user_id)
        with self._conn:
            self._conn.execute(
                "UPDATE users SET proxy_url = ?, updated_at = ? WHERE tg_user_id = ?",
                (proxy_url.strip(), now, tg_user_id),
            )
        updated = self.get_user(tg_user_id)
        assert updated is not None
        return updated

    def set_user_paused(self, tg_user_id: int, reason: str) -> None:
        now = int(time.time())
        self.ensure_user(tg_user_id)
        with self._conn:
            self._conn.execute(
                "UPDATE users SET paused_reason = ?, updated_at = ? WHERE tg_user_id = ?",
                (reason, now, tg_user_id),
            )

    def update_user_last_poll(self, tg_user_id: int, polled_at: int | None = None) -> None:
        ts = polled_at if polled_at is not None else int(time.time())
        with self._conn:
            self._conn.execute(
                "UPDATE users SET last_poll_at = ?, updated_at = ? WHERE tg_user_id = ?",
                (ts, ts, tg_user_id),
            )

    # -------------------- Subscription Operations --------------------

    def count_subscriptions(self, tg_user_id: int) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS cnt FROM subscriptions WHERE tg_user_id = ?",
            (tg_user_id,),
        ).fetchone()
        return int(row["cnt"]) if row else 0

    def count_all_subscriptions(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) AS cnt FROM subscriptions").fetchone()
        return int(row["cnt"]) if row else 0

    def list_subscriptions(
        self,
        tg_user_id: int,
        *,
        enabled_only: bool = False,
    ) -> list[Subscription]:
        if enabled_only:
            rows = self._conn.execute(
                """
                SELECT * FROM subscriptions
                WHERE tg_user_id = ? AND enabled = 1
                ORDER BY created_at ASC
                """,
                (tg_user_id,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT * FROM subscriptions
                WHERE tg_user_id = ?
                ORDER BY created_at ASC
                """,
                (tg_user_id,),
            ).fetchall()
        return [self._row_to_sub(r) for r in rows]

    def list_pollable_subscriptions(self) -> list[Subscription]:
        """Lists enabled subscriptions belonging to proxy-configured, logged-in, non-paused users."""
        rows = self._conn.execute(
            """
            SELECT s.*
            FROM subscriptions s
            INNER JOIN users u ON u.tg_user_id = s.tg_user_id
            WHERE s.enabled = 1
              AND u.paused_reason = ''
              AND u.proxy_url != ''
              AND COALESCE(json_extract(u.session_json, '$.token.access_token'), '') != ''
            ORDER BY s.created_at ASC
            """
        ).fetchall()
        return [self._row_to_sub(r) for r in rows]

    def get_subscription(self, tg_user_id: int, member_id: str) -> Subscription | None:
        row = self._conn.execute(
            "SELECT * FROM subscriptions WHERE tg_user_id = ? AND member_id = ?",
            (tg_user_id, member_id),
        ).fetchone()
        return self._row_to_sub(row) if row else None

    def find_subscription(self, tg_user_id: int, identifier: str) -> Subscription | None:
        row = self._conn.execute(
            """
            SELECT * FROM subscriptions
            WHERE tg_user_id = ?
              AND (member_id = ? OR url_token = ? OR name = ?)
            LIMIT 1
            """,
            (tg_user_id, identifier, identifier, identifier),
        ).fetchone()
        return self._row_to_sub(row) if row else None

    def upsert_subscription(
        self,
        tg_user_id: int,
        *,
        member_id: str,
        url_token: str,
        name: str,
        headline: str = "",
        follower_count: int = 0,
        mode: SubscriptionMode = SubscriptionMode.ORIGIN,
        last_activity_at: int = 0,
        baseline_keys: Iterable[str] = (),
    ) -> tuple[Subscription, bool]:
        """Inserts or updates a user's subscription. Returns (subscription, created_new)."""
        self.ensure_user(tg_user_id)
        now = int(time.time())
        existing = self.get_subscription(tg_user_id, member_id)
        if existing is None:
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO subscriptions(
                        tg_user_id, member_id, url_token, name, headline, follower_count,
                        mode, enabled, last_activity_at, last_checked_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                    """,
                    (
                        tg_user_id,
                        member_id,
                        url_token,
                        name,
                        headline,
                        follower_count,
                        mode.value,
                        last_activity_at,
                        now,
                        now,
                    ),
                )
                self._insert_seen(tg_user_id, member_id, baseline_keys, now)
            sub = self.get_subscription(tg_user_id, member_id)
            assert sub is not None
            return sub, True

        with self._conn:
            self._conn.execute(
                """
                UPDATE subscriptions
                SET url_token = ?, name = ?, headline = ?, follower_count = ?,
                    enabled = 1, last_checked_at = ?
                WHERE tg_user_id = ? AND member_id = ?
                """,
                (
                    url_token,
                    name,
                    headline,
                    follower_count,
                    now,
                    tg_user_id,
                    member_id,
                ),
            )
        sub = self.get_subscription(tg_user_id, member_id)
        assert sub is not None
        return sub, False

    def set_mode(
        self,
        tg_user_id: int,
        member_id: str,
        mode: SubscriptionMode,
    ) -> Subscription | None:
        with self._conn:
            self._conn.execute(
                "UPDATE subscriptions SET mode = ? WHERE tg_user_id = ? AND member_id = ?",
                (mode.value, tg_user_id, member_id),
            )
        return self.get_subscription(tg_user_id, member_id)

    def set_enabled(
        self,
        tg_user_id: int,
        member_id: str,
        enabled: bool,
    ) -> Subscription | None:
        with self._conn:
            self._conn.execute(
                "UPDATE subscriptions SET enabled = ? WHERE tg_user_id = ? AND member_id = ?",
                (1 if enabled else 0, tg_user_id, member_id),
            )
        return self.get_subscription(tg_user_id, member_id)

    def remove_subscription(self, tg_user_id: int, member_id: str) -> bool:
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM subscriptions WHERE tg_user_id = ? AND member_id = ?",
                (tg_user_id, member_id),
            )
        return cur.rowcount > 0

    def _advance_cursor(self, uid: int, member: str, watermark: int) -> None:
        self._conn.execute(
            """UPDATE subscriptions SET last_activity_at = MAX(last_activity_at, ?),
                   last_checked_at = ? WHERE tg_user_id = ? AND member_id = ?""",
            (watermark, int(time.time()), uid, member),
        )

    def stage_delivery(
        self, sub: Subscription, events: list[FeedEvent], skipped: set[str], watermark: int
    ) -> None:
        """Commit a complete batch before sending. Only the last ACK advances its cursor."""
        uid, member = sub.tg_user_id, sub.member_id
        with self._conn:
            self._insert_seen(uid, member, skipped, int(time.time()))
            if not events:
                self._advance_cursor(uid, member, watermark)
                return
            self._conn.executemany(
                """INSERT INTO pending_deliveries
                   (tg_user_id, member_id, target_key, event_json, watermark)
                   VALUES (?, ?, ?, ?, ?)""",
                [
                    (
                        uid,
                        member,
                        ev.target_key,
                        json.dumps(asdict(ev), ensure_ascii=False),
                        watermark,
                    )
                    for ev in events
                ],
            )

    def pending_events(self, sub: Subscription) -> list[tuple[int, FeedEvent]]:
        rows = self._conn.execute(
            """SELECT id, event_json FROM pending_deliveries
               WHERE tg_user_id = ? AND member_id = ? ORDER BY id""",
            (sub.tg_user_id, sub.member_id),
        )
        result = []
        for row in rows:
            fields = json.loads(row["event_json"])
            fields["category"] = EventCategory(fields["category"])
            result.append((row["id"], FeedEvent(**fields)))
        return result

    def delivery_active(self, delivery_id: int) -> bool:
        """Recheck each queued event after awaiting the previous Telegram response."""
        return (
            self._conn.execute(
                """SELECT 1 FROM pending_deliveries d
               JOIN subscriptions s USING (tg_user_id, member_id)
               JOIN users u USING (tg_user_id)
               WHERE d.id = ? AND s.enabled = 1 AND u.paused_reason = ''
                 AND u.proxy_url != ''
                 AND COALESCE(json_extract(u.session_json, '$.token.access_token'), '') != ''""",
                (delivery_id,),
            ).fetchone()
            is not None
        )

    def acknowledge_delivery(self, sub: Subscription, delivery_id: int) -> None:
        uid, member = sub.tg_user_id, sub.member_id
        with self._conn:
            row = self._conn.execute(
                """DELETE FROM pending_deliveries WHERE id = ? AND tg_user_id = ?
                   AND member_id = ? RETURNING target_key, watermark""",
                (delivery_id, uid, member),
            ).fetchone()
            if row is None:  # subscription removed while a send was in flight
                return
            self._insert_seen(uid, member, [row["target_key"]], int(time.time()))
            if not self._conn.execute(
                "SELECT 1 FROM pending_deliveries WHERE tg_user_id = ? AND member_id = ? LIMIT 1",
                (uid, member),
            ).fetchone():
                self._advance_cursor(uid, member, row["watermark"])

    def get_seen_targets(
        self, tg_user_id: int, member_id: str, candidates: set[str] | None = None
    ) -> set[str]:
        sql = "SELECT target_key FROM seen_targets WHERE tg_user_id = ? AND member_id = ?"
        params: list[int | str] = [tg_user_id, member_id]
        if candidates is not None:
            if not candidates:
                return set()
            sql += " AND target_key IN (SELECT value FROM json_each(?))"
            params.append(json.dumps(list(candidates)))
        return {row["target_key"] for row in self._conn.execute(sql, params)}

    def mark_targets_seen(
        self,
        tg_user_id: int,
        member_id: str,
        target_keys: Iterable[str],
        *,
        seen_at: int | None = None,
    ) -> None:
        with self._conn:
            self._insert_seen(
                tg_user_id,
                member_id,
                target_keys,
                seen_at if seen_at is not None else int(time.time()),
            )

    def _insert_seen(
        self, tg_user_id: int, member_id: str, target_keys: Iterable[str], ts: int
    ) -> None:
        keys = [k for k in dict.fromkeys(target_keys) if k]
        if not keys:
            return
        self._conn.executemany(
            """
            INSERT INTO seen_targets(tg_user_id, member_id, target_key, first_seen_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(tg_user_id, member_id, target_key) DO NOTHING
            """,
            [(tg_user_id, member_id, k, ts) for k in keys],
        )
        count_row = self._conn.execute(
            "SELECT COUNT(*) AS cnt FROM seen_targets WHERE tg_user_id = ? AND member_id = ?",
            (tg_user_id, member_id),
        ).fetchone()
        if count_row and int(count_row["cnt"]) > self.MAX_SEEN_PER_MEMBER:
            self._conn.execute(
                """
                DELETE FROM seen_targets
                WHERE tg_user_id = ? AND member_id = ?
                  AND target_key NOT IN (
                      SELECT target_key FROM seen_targets
                      WHERE tg_user_id = ? AND member_id = ?
                      ORDER BY first_seen_at DESC, rowid DESC
                      LIMIT ?
                  )
                """,
                (
                    tg_user_id,
                    member_id,
                    tg_user_id,
                    member_id,
                    self.KEEP_SEEN_PER_MEMBER,
                ),
            )
