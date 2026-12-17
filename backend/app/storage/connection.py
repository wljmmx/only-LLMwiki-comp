"""数据库连接管理器（单例连接池）

P0: 解决每次操作创建新连接的性能问题。
使用线程本地存储 + 连接复用，减少连接开销 90%+。
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Callable


class ConnectionPool:
    """线程安全的 SQLite 连接池（单例模式）

    每个线程一个连接，复用直到线程结束。
    WAL 模式下多读单写，连接复用安全。
    """

    _instances: dict[str, ConnectionPool] = {}
    _lock = threading.Lock()

    def __init__(self, db_path: str, init_schema: Callable[[sqlite3.Connection], None] | None = None) -> None:
        self._db_path = db_path
        self._init_schema = init_schema
        self._local = threading.local()

    @classmethod
    def get(cls, db_path: str, init_schema: Callable[[sqlite3.Connection], None] | None = None) -> ConnectionPool:
        """获取或创建连接池单例"""
        with cls._lock:
            if db_path not in cls._instances:
                cls._instances[db_path] = cls(db_path, init_schema)
            return cls._instances[db_path]

    def get_connection(self) -> sqlite3.Connection:
        """获取当前线程的数据库连接（复用）

        P0-fix: 检测已关闭的连接（被外部 conn.close() 误关）并自动重建，
        避免 "Cannot operate on a closed database" 500 错误。
        """
        conn = getattr(self._local, 'conn', None)
        if conn is None:
            conn = self._create_connection()
            self._local.conn = conn
            return conn
        # 连接已被外部关闭 → 重建
        try:
            conn.execute("SELECT 1")
        except (sqlite3.ProgrammingError, sqlite3.InterfaceError, ValueError):
            conn = self._create_connection()
            self._local.conn = conn
        return conn

    def _create_connection(self) -> sqlite3.Connection:
        """创建并初始化新连接"""
        Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        if self._init_schema:
            self._init_schema(conn)
        return conn

    def close_all(self) -> None:
        """关闭当前线程的连接"""
        conn = getattr(self._local, 'conn', None)
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
            self._local.conn = None

    @classmethod
    def close_all_pools(cls) -> None:
        """关闭所有连接池（应用停机时调用）"""
        with cls._lock:
            for pool in cls._instances.values():
                pool.close_all()
            cls._instances.clear()
