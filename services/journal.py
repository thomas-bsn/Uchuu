"""Copie les logs en base pour la page /admin : ils survivent aux redémarrages."""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor

from services.bot_store import BotStore


class JournalHandler(logging.Handler):
    def __init__(self, store: BotStore):
        super().__init__(logging.INFO)
        self.store = store
        # Écriture hors de la boucle asyncio, dans l'ordre d'arrivée. Jamais arrêtée dans close() :
        # uvicorn ferme tous les handlers existants quand il configure ses propres logs.
        self._writer = ThreadPoolExecutor(1, thread_name_prefix="journal")

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = record.getMessage()
            if record.exc_info and record.exc_info[1] is not None:
                text += f" ({type(record.exc_info[1]).__name__}: {record.exc_info[1]})"
            self._writer.submit(self._write, record, text)
        except Exception:
            self.handleError(record)

    def _write(self, record: logging.LogRecord, text: str) -> None:
        try:
            self.store.add_log(record.created, record.levelname, text)
        except Exception:
            self.handleError(record)
