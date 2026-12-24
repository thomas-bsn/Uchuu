"""Dernières lignes de log gardées en mémoire pour la page /admin."""
from __future__ import annotations

import logging
from collections import deque


class JournalHandler(logging.Handler):
    # shortcut: en mémoire, vidé à chaque redémarrage ; passer en base si l'historique manque
    def __init__(self, size: int = 200):
        super().__init__(logging.INFO)
        self.entries: deque[dict] = deque(maxlen=size)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = record.getMessage()
            if record.exc_info and record.exc_info[1] is not None:
                text += f" ({type(record.exc_info[1]).__name__}: {record.exc_info[1]})"
            self.entries.append({"at": record.created, "level": record.levelname, "source": record.name, "text": text})
        except Exception:
            self.handleError(record)


journal = JournalHandler()
