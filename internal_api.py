from fastapi import Depends, FastAPI
from fastapi.responses import RedirectResponse

from bot_settings import BotSettings
from controllers.admin_controller import require_enabled, router as admin_router
from controllers.match_history_controller import router as match_history_router
from controllers.shameless_controller import router as shameless_router
from services.shameless_store import ProcessedEventStore


def create_internal_api(bot, settings: BotSettings):
    app = FastAPI(title="Internal Bot API")
    app.include_router(match_history_router)
    app.include_router(shameless_router)
    app.include_router(admin_router)

    @app.get("/", dependencies=[Depends(require_enabled)], include_in_schema=False)
    def home():
        return RedirectResponse("/admin")  # 307 : temporaire, les navigateurs ne la retiennent pas

    app.state.bot = bot
    app.state.bot_loop = bot.loop
    app.state.settings = settings
    app.state.shameless_events_store = ProcessedEventStore(settings.shameless.db_path)
    return app
