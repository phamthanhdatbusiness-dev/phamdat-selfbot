import time
import threading

from modules.utils.logger import get_logger
from modules.utils import topgg
from modules.bots.owo import runtime as owo
from modules.bots.pokemeow import runtime as pokemeow
from modules.bots.karuta import runtime as karuta
from modules.extensions.quest import runtime as quest
from modules.extensions.topgg import runtime as topgg_runtime

logger = get_logger('bot')

BOTS = {'owo': owo, 'pokemeow': pokemeow, 'karuta': karuta}
EXTENSIONS = {'quest': quest, 'topgg': topgg_runtime}

_running = False
_lock = threading.Lock()


class BotManager:
    def __init__(self):
        self._start_time = None

    def boot(self):
        for name, bot in BOTS.items():
            try:
                bot.boot()
            except Exception:
                logger.exception(f'Failed to initialize {name}')

    @staticmethod
    def reload():
        for name, bot in BOTS.items():
            if hasattr(bot, 'reload'):
                try:
                    bot.reload()
                except Exception:
                    logger.exception(f'Failed to reload {name}')

    def start(self):
        global _running
        with _lock:
            if _running:
                return
            BotManager.reload()
            topgg.clear_stop()
            for name, bot in BOTS.items():
                try:
                    bot.start_macro()
                except Exception:
                    logger.exception(f'Failed to start {name}')
            for name, ext in EXTENSIONS.items():
                try:
                    ext.start()
                except Exception:
                    logger.exception(f'Failed to start {name}')
            _running = True
            self._start_time = time.time()
        logger.info('Started')

    def stop(self):
        global _running
        with _lock:
            if not _running:
                return
            for name, bot in BOTS.items():
                try:
                    bot.stop_macro()
                except Exception:
                    logger.exception(f'Failed to stop {name}')
            for name, ext in EXTENSIONS.items():
                try:
                    ext.stop()
                except Exception:
                    logger.exception(f'Failed to stop {name}')
            topgg.stop()
            _running = False
            self._start_time = None
        logger.info('Stopped')

    def shutdown(self):
        for bot in BOTS.values():
            bot.shutdown()
        for ext in EXTENSIONS.values():
            ext.stop()
        topgg.stop()

    def is_running(self):
        return _running

    def start_time(self):
        return self._start_time

    def status(self):
        return {name: bot.status() for name, bot in BOTS.items() if hasattr(bot, 'status')}

    def solve_captcha(self, captcha, answer=None):
        bot = BOTS.get(captcha.get('bot'))
        if bot and hasattr(bot, 'solve_captcha'):
            return bot.solve_captcha(captcha, answer)
        return None

    def delete_captcha(self, captcha):
        bot = BOTS.get(captcha.get('bot'))
        if bot and hasattr(bot, 'delete_captcha'):
            return bot.delete_captcha(captcha)
        return None
