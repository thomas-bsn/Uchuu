"""Réglages du bot modifiables sans redéployer : préfixe, mode troll et targets (même SQLite que le reste)."""
from __future__ import annotations

from pathlib import Path

from services.sqlite_store import SqliteStore

# Targets d'origine, importées une seule fois ; ensuite seule la base compte.
TARGETS_FILE = Path(__file__).resolve().parent.parent / "include" / "target.txt"


def parse_targets(text: str) -> list[tuple[int, str]]:
    """Lignes `nom:id` ; `#` = commentaire."""
    lines = (line.strip() for line in text.splitlines())
    pairs = (line.split(":") for line in lines if line and not line.startswith("#"))
    return [(int(user_id), name.strip()) for name, user_id in pairs]


class BotStore(SqliteStore):
    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS bot_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS troll_targets (user_id INTEGER PRIMARY KEY, name TEXT NOT NULL)",
    )

    def create_schema(self) -> None:
        super().create_schema()
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            seeded = conn.execute("INSERT OR IGNORE INTO bot_settings VALUES ('targets_imported', '1')").rowcount
            if seeded:
                conn.executemany(
                    "INSERT OR IGNORE INTO troll_targets VALUES (?, ?)",
                    parse_targets(TARGETS_FILE.read_text(encoding="utf-8")),
                )
            conn.execute("COMMIT")

    def _get(self, key: str) -> str | None:
        with self._conn() as conn:
            row = conn.execute("SELECT value FROM bot_settings WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def _set(self, key: str, value: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO bot_settings VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def prefix(self) -> str | None:
        """Préfixe choisi depuis /admin ; None = celui de BOT_PREFIX."""
        return self._get("prefix")

    def set_prefix(self, prefix: str) -> None:
        self._set("prefix", prefix)

    def troll_enabled(self) -> bool:
        return self._get("troll_enabled") == "1"

    def set_troll_enabled(self, enabled: bool) -> None:
        self._set("troll_enabled", "1" if enabled else "0")

    def targets(self) -> dict[int, str]:
        with self._conn() as conn:
            return dict(conn.execute("SELECT user_id, name FROM troll_targets ORDER BY name"))

    def add_target(self, user_id: int, name: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO troll_targets VALUES (?, ?) ON CONFLICT(user_id) DO UPDATE SET name = excluded.name",
                (user_id, name),
            )

    def remove_target(self, user_id: int) -> bool:
        with self._conn() as conn:
            return conn.execute("DELETE FROM troll_targets WHERE user_id = ?", (user_id,)).rowcount == 1
