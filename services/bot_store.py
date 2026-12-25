"""Réglages du bot modifiables sans redéployer : préfixe, statut, Shameless, mode troll, targets, journal (même SQLite que le reste)."""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from services.sqlite_store import SqliteStore

logger = logging.getLogger(__name__)

# Targets d'origine, importées une seule fois ; ensuite seule la base compte.
TARGETS_FILE = Path(__file__).resolve().parent.parent / "include" / "target.txt"

JOURNAL_SIZE = 500
USAGE_DAYS = 15  # 14 jours affichés, plus la marge du fuseau horaire


def parse_targets(text: str) -> list[tuple[int, str]]:
    """Lignes `nom:id` ; `#` = commentaire."""
    lines = (line.strip() for line in text.splitlines())
    pairs = (line.split(":") for line in lines if line and not line.startswith("#"))
    return [(int(user_id), name.strip()) for name, user_id in pairs]


class BotStore(SqliteStore):
    SCHEMA = (
        "CREATE TABLE IF NOT EXISTS bot_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS troll_targets (user_id INTEGER PRIMARY KEY, name TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS journal (id INTEGER PRIMARY KEY, at REAL NOT NULL, level TEXT NOT NULL, text TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS command_uses (at REAL NOT NULL, command TEXT NOT NULL)",
        "CREATE INDEX IF NOT EXISTS command_uses_at ON command_uses (at)",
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

    def status(self) -> str | None:
        """Statut Discord choisi depuis /admin ; None = celui de BOT_STATUS."""
        return self._get("status")

    def set_status(self, status: str) -> None:
        self._set("status", status)

    def shameless(self) -> dict:
        """Champs de `ShamelessSettings` choisis depuis /admin ; un champ absent garde sa variable SHAMELESS_*."""
        with self._conn() as conn:
            rows = conn.execute("SELECT key, value FROM bot_settings WHERE key LIKE 'shameless.%'").fetchall()
        values = {}
        for key, value in rows:
            try:
                values[key.removeprefix("shameless.")] = json.loads(value)
            except ValueError:
                text = f"réglage « {key} » illisible, ignoré : la variable d'environnement le remplace"
                logger.warning(text)
                self.add_log(time.time(), "WARNING", text)  # lu au démarrage, avant que le journal écoute les logs
        return values

    def set_shameless(self, values: dict, *, forget: bool = False) -> None:
        """`forget` : efface aussi ce qui vient de l'ancien Shameless (events, votes, messages, présences)."""
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")  # tout ou rien : une clé sans les deux autres couperait la liaison
            conn.executemany(
                "INSERT INTO bot_settings VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                [(f"shameless.{name}", json.dumps(value)) for name, value in values.items()],
            )
            if forget:
                tables = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name GLOB 'shameless_*'")
                for (table,) in tables.fetchall():
                    conn.execute(f"DELETE FROM {table}")
            conn.execute("COMMIT")

    def add_log(self, at: float, level: str, text: str) -> None:
        with self._conn() as conn:
            row_id = conn.execute("INSERT INTO journal (at, level, text) VALUES (?, ?, ?)", (at, level, text)).lastrowid
            conn.execute("DELETE FROM journal WHERE id <= ?", (row_id - JOURNAL_SIZE,))

    def journal(self) -> list[dict]:
        """Lignes gardées, la plus récente d'abord."""
        with self._conn() as conn:
            rows = conn.execute("SELECT at, level, text FROM journal ORDER BY id DESC").fetchall()
        return [{"at": at, "level": level, "text": text} for at, level, text in rows]

    def add_command_use(self, command: str) -> None:
        now = time.time()
        with self._conn() as conn:
            conn.execute("INSERT INTO command_uses VALUES (?, ?)", (now, command))
            conn.execute("DELETE FROM command_uses WHERE at < ?", (now - USAGE_DAYS * 86400,))

    def command_uses(self) -> list[dict]:
        """Utilisations par heure et par commande : le navigateur regroupe par jour, dans son fuseau."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT CAST(at / 3600 AS INTEGER) * 3600 AS hour, command, COUNT(*)"
                " FROM command_uses GROUP BY hour, command"
            ).fetchall()
        return [{"at": hour, "command": command, "count": count} for hour, command, count in rows]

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
