import asyncio
import threading

from modules.bots.pokemeow.captcha import Captcha
from modules.bots.pokemeow.client import PokeMeowClient
from modules.utils import cache
from modules.utils.data_store import read_json
from modules.utils.logger import get_logger


logger = get_logger('pokemeow')
loop = None
thread = None
clients = []


def status():
    accounts = read_json('data/bots/pokemeow.json', {}) or {}
    return {'running': any(client.macro_enabled for client in clients), 'accounts': len(clients), 'configured': len(accounts), 'captchas': cache.count('pokemeow')}


def boot():
    global loop, thread
    if loop:
        return
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=_run_loop, name='pokemeow_runtime', daemon=True)
    thread.start()
    asyncio.run_coroutine_threadsafe(_start_accounts(), loop)


def _run_loop():
    asyncio.set_event_loop(loop)
    loop.run_forever()


def _accounts():
    accounts = read_json('data/bots/pokemeow.json', {}) or {}
    return {token: config for token, config in accounts.items() if token and isinstance(config, dict)}


async def _start_accounts():
    accounts = _accounts()
    if not accounts:
        logger.warning('No PokéMeow accounts configured')
        return
    for index, (token, config) in enumerate(accounts.items(), 1):
        client = PokeMeowClient(token, config)
        clients.append(client)
        asyncio.create_task(_run_client(client), name=f'pokemeow-account-{index}')
        logger.info(f'Initializing account ({index}/{len(accounts)})')


async def _run_client(client):
    try:
        await client.start(client.token)
    except asyncio.CancelledError:
        pass
    except Exception as error:
        logger.warning(f'PokéMeow client error: {error}')
    finally:
        if not client.is_closed():
            await client.close()
        if client in clients:
            clients.remove(client)


def start_macro():
    if loop and loop.is_running():
        for client in clients:
            asyncio.run_coroutine_threadsafe(client.start_macro(), loop)


def stop_macro():
    if loop and loop.is_running():
        for client in clients:
            asyncio.run_coroutine_threadsafe(client.stop_macro(), loop)


def solve_captcha(captcha, answer=None):
    if not loop or not loop.is_running():
        return None
    client = _find_client(captcha)
    return asyncio.run_coroutine_threadsafe(Captcha.submit(client, answer), loop) if client else None


def delete_captcha(captcha):
    if not loop or not loop.is_running():
        return None
    client = _find_client(captcha)
    return asyncio.run_coroutine_threadsafe(Captcha.clear(client), loop) if client else None


def _find_client(captcha):
    return next((client for client in clients if client.user and str(client.user.id) == str(captcha.get('user_id'))), None)


def reload():
    if loop and loop.is_running():
        asyncio.run_coroutine_threadsafe(_reload(), loop).result(timeout=60)


async def _reload():
    await asyncio.gather(*(client.close_runtime() for client in clients), return_exceptions=True)
    clients.clear()
    await _start_accounts()


def shutdown():
    global loop, thread
    if not loop:
        return
    if loop.is_running():
        try:
            asyncio.run_coroutine_threadsafe(_close_all(), loop).result(timeout=20)
        except Exception:
            logger.exception('PokéMeow shutdown failed')
        loop.call_soon_threadsafe(loop.stop)
    if thread:
        thread.join(timeout=10)
    clients.clear()
    loop = None
    thread = None


async def _close_all():
    await asyncio.gather(*(client.close_runtime() for client in clients), return_exceptions=True)
