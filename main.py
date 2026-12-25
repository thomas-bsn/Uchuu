import asyncio
import logging
import os
import secrets
import sys
import threading
import time

import discord
import uvicorn
from discord.ext import commands
from dotenv import load_dotenv

from bot_settings import BotSettings, SettingsError
from internal_api import create_internal_api
from services.bot_store import BotStore
from services.journal import JournalHandler

logger = logging.getLogger(__name__)

EXTENSIONS = [
    "commands.ping",
    "commands.troll",
    "commands.help",
    "commands.clean",
    "commands.profile_pictures",
    "cogs.shameless_team_moves",
    "cogs.shameless_games",
    "cogs.shameless_links",
    "cogs.shameless_pronostics",
    "cogs.shameless_votes",
    "cogs.shameless_clips",
    "cogs.secret_santa",
]


class MyBot(commands.Bot):
    """Porte la config unique : chaque `setup(bot)` d'extension la passe à son cog."""

    def __init__(self, settings: BotSettings):
        self.store = BotStore(settings.shameless.db_path)
        self._apply_shameless(settings.shameless, self.store.shameless())
        super().__init__(command_prefix=self.store.prefix() or settings.discord.prefix, intents=discord.Intents.all())
        self.settings = settings
        self.started_at = time.time()

    @staticmethod
    def _apply_shameless(shameless, values: dict) -> None:
        """Modifie l'objet partagé par les cogs et l'API : le changement vaut tout de suite."""
        for name, value in values.items():
            if hasattr(shameless, name):  # réglage d'une autre version du bot : ignoré
                setattr(shameless, name, value)

    async def set_shameless(self, values: dict) -> None:
        current = (self.settings.shameless.api_url or "").rstrip("/").lower()
        moved = values.get("api_url", current).lower() != current
        if moved:  # autre Shameless, mêmes numéros de Game : l'ancien ne doit pas passer pour un doublon
            values = {**values, "link_id": secrets.token_hex(4)}
        await asyncio.to_thread(self.store.set_shameless, values, forget=moved)
        self._apply_shameless(self.settings.shameless, values)

    async def set_prefix(self, prefix: str) -> None:
        """Change le préfixe tout de suite et pour les prochains démarrages."""
        await asyncio.to_thread(self.store.set_prefix, prefix)
        self.command_prefix = prefix
        logger.info("préfixe des commandes : %s", prefix)

    async def setup_hook(self):
        # Ici on est dans le bon contexte async, donc OK
        self.runtime_loop = asyncio.get_running_loop()

        for ext in EXTENSIONS:
            await self.load_extension(ext)

    async def set_status(self, status: str) -> None:
        await asyncio.to_thread(self.store.set_status, status)
        if self.is_ready():  # sinon on_ready l'appliquera
            await self.change_presence(activity=discord.Game(status))
        logger.info("statut Discord : %s", status)

    async def on_command_completion(self, ctx):
        # Jamais les arguments : `santa <numéro>` y révélerait un binôme
        logger.info("%s a utilisé %s (%s)", ctx.author, ctx.command.qualified_name, ctx.guild or "MP")
        await asyncio.to_thread(self.store.add_command_use, ctx.command.qualified_name)

    async def on_command_error(self, ctx, error):
        """Réponse commune à toutes les commandes ; une erreur inattendue part dans les logs."""
        if isinstance(error, commands.CommandNotFound):
            return
        usage = f"Voir `{ctx.prefix}help {ctx.command.qualified_name}`." if ctx.command else ""
        if isinstance(error, commands.PrivateMessageOnly):
            text = "❌ Commande à utiliser en MP avec le bot."
        elif isinstance(error, commands.NoPrivateMessage):
            text = "❌ Commande utilisable uniquement sur un serveur."
        elif isinstance(error, commands.CheckFailure):
            text = "⛔ Tu n'es pas autorisé à utiliser cette commande."
        elif isinstance(error, commands.MissingRequiredArgument):
            text = f"❌ Argument manquant : `{error.param.name}`. {usage}"
        elif isinstance(error, commands.UserInputError):
            text = f"❌ Argument invalide. {usage}"
        else:
            logger.error("commande %s : erreur inattendue", ctx.command, exc_info=error)
            text = "❌ Erreur inattendue, voir les logs du bot."
        await ctx.send(text)

    async def on_ready(self):
        print(f"{self.user.name} est prêt.")
        await self.change_presence(activity=discord.Game(self.store.status() or self.settings.discord.status))


def run_internal_api(bot: MyBot, settings: BotSettings):
    app = create_internal_api(bot, settings)
    config = uvicorn.Config(
        app,
        host=settings.internal_api.host,
        port=settings.internal_api.port,
        log_level="info",
    )
    uvicorn.Server(config).run()


def main():
    load_dotenv()
    try:
        settings = BotSettings.from_env(os.environ)
    except SettingsError as error:
        sys.exit(str(error))

    bot = MyBot(settings)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.StreamHandler(), JournalHandler(bot.store)],
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)  # une ligne par requête sinon

    threading.Thread(target=run_internal_api, args=(bot, settings), daemon=True).start()
    bot.run(settings.discord.token, log_handler=None)  # logs déjà configurés ci-dessus


if __name__ == "__main__":
    main()
