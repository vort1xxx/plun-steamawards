from aiogram.types import BotCommand
from playerokapi.enums import EventTypes
from .meta import *
from .engine import start,stop,on_new_deal,on_new_message,on_rolled_back
from .menu import router

async def telegram_init(bot):
    try:
        commands=await bot.bot.get_my_commands()
        if NAME not in {c.command for c in commands}:
            await bot.bot.set_my_commands([*commands,BotCommand(command=NAME,description='Steam Awards')])
    except Exception:pass

BOT_EVENT_HANDLERS={'ON_MODULE_ENABLED':[start],'ON_MODULE_DISABLED':[stop],'ON_TELEGRAM_BOT_INIT':[telegram_init]}
PLAYEROK_EVENT_HANDLERS={EventTypes.NEW_DEAL:[on_new_deal],EventTypes.NEW_MESSAGE:[on_new_message],EventTypes.DEAL_ROLLED_BACK:[on_rolled_back]}
TELEGRAM_BOT_ROUTERS=[router]
