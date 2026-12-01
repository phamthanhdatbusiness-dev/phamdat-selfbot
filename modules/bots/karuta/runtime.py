import asyncio
import sys
import threading
import time

from modules.bots.karuta.client import KarutaClient
from modules.bots.karuta.defaults import KARUTA_DEFAULT_CONFIG
from modules.bots.karuta.filter import (
    CARD_EMOJIS, companion_indices, drop_size, message_text, pick_best,
    select_explicit, urgent_index,
)
from modules.utils.data_store import deep_merge, read_json, read_lines
from modules.utils.logger import get_logger


logger = get_logger('karuta')
loop = None
thread = None
clients = []
config = None
macro_task = None
claimed = set()
processing = set()
next_grab = {}


def status():
    return {'running': bool(macro_task and not macro_task.done()), 'accounts': len(clients), 'configured': len(read_lines('data/bots/karuta.txt'))}


def boot():
    global loop, thread
    if loop:
        return
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=_run_loop, name='karuta_runtime', daemon=True)
    thread.start()
    asyncio.run_coroutine_threadsafe(_start_accounts(), loop)


def _run_loop():
    asyncio.set_event_loop(loop)
    loop.run_forever()


def _config():
    return deep_merge(KARUTA_DEFAULT_CONFIG, read_json('data/bots/karuta.json', {}) or {})


async def _start_accounts():
    global config
    config = _config()
    tokens = read_lines('data/bots/karuta.txt')
    if not tokens:
        logger.warning('No Karuta accounts configured')
        return
    for index, token in enumerate(tokens, 1):
        client = KarutaClient(token, config, sys.modules[__name__])
        clients.append(client)
        asyncio.create_task(_run_client(client), name=f'karuta-account-{index}')
        logger.info(f'Initializing account ({index}/{len(tokens)})')


async def _run_client(client):
    try:
        await client.start(client.token)
    except asyncio.CancelledError:
        pass
    except Exception as error:
        logger.warning(f'Karuta client error: {error}')
    finally:
        if not client.is_closed():
            await client.close()
        if client in clients:
            clients.remove(client)


def start_macro():
    if loop and loop.is_running():
        asyncio.run_coroutine_threadsafe(_start_macro(), loop)


async def _start_macro():
    global macro_task
    for client in clients:
        await client.start_macro()
    if macro_task is None or macro_task.done():
        macro_task = asyncio.create_task(_drop_loop(), name='karuta-drop')


def stop_macro():
    if loop and loop.is_running():
        asyncio.run_coroutine_threadsafe(_stop_macro(), loop)


async def _stop_macro():
    global macro_task
    if macro_task:
        macro_task.cancel()
        await asyncio.gather(macro_task, return_exceptions=True)
        macro_task = None
    await asyncio.gather(*(client.stop_macro() for client in clients), return_exceptions=True)


async def _drop_loop():
    index = 0
    try:
        while True:
            available = [client for client in clients if client.drop_channel]
            if available:
                client = available[index % len(available)]
                index += 1
                try:
                    await client.drop()
                except Exception:
                    logger.exception('Karuta drop command failed')
                await asyncio.sleep(int(config['drop']['cooldown']))
            else:
                await asyncio.sleep(30)
    except asyncio.CancelledError:
        pass


async def handle_drop(source, message):
    if message.id in claimed or message.id in processing or not config or not drop_size(message):
        return
    processing.add(message.id)
    deadline = time.monotonic() + 65
    try:
        cards = await source.read_cards(message, deadline)
        count = drop_size(message)
        if (
            not cards or len(cards) != count
            or [card.get('index') for card in cards] != list(range(count))
        ):
            logger.warning(f'Karuta drop {message.id}: card data could not be verified')
            return

        policy = config['filter']
        index = select_explicit(cards, policy)
        if index is None:
            index = urgent_index(cards, policy.get('ultra_low_print_threshold', 100))
        if index is None:
            for card in cards:
                if time.monotonic() >= deadline:
                    break
                card['wishes'] = await source.lookup_wishes(card, deadline)
            index, score = pick_best(cards, policy)
            if index is None:
                if policy.get('grab_unknown'):
                    index = 0
                else:
                    logger.info(f'Ignored Karuta drop {message.id}: no card met the configured filter')
                    return
            else:
                logger.info(f'Selected Karuta card {index + 1} (score={score:.4f})')
        else:
            logger.info(f'Selected Karuta card {index + 1} by configured card filter')
        await _grab(message, index)
    except asyncio.CancelledError:
        raise
    except Exception as error:
        logger.warning(f'Karuta drop {message.id} could not be processed: {error}')
    finally:
        processing.discard(message.id)


async def handle_companion(message):
    if not config or int(config['filter']['companion_bot_id'] or 0) != message.author.id:
        return
    indices = companion_indices(message, config['filter']['companion_emojis'])
    if not indices:
        return
    referenced = message.reference.message_id
    channel = message.channel
    try:
        drop = await channel.fetch_message(referenced)
    except Exception:
        return
    if drop.author.id == KarutaClient.BOT_ID:
        await _grab(drop, indices[0])


async def _grab(message, index):
    if message.id in claimed or index >= drop_size(message):
        return
    now = time.time()
    client = next((item for item in clients if item.macro_enabled and next_grab.get(item.user.id, 0) <= now), None)
    if client is None:
        logger.info(f'Ignored Karuta drop {message.id}: no account is off cooldown')
        return
    claimed.add(message.id)
    try:
        channel = client.get_channel(message.channel.id)
        if channel is None:
            raise RuntimeError('Drop channel is unavailable for selected account')
        drop = await channel.fetch_message(message.id)
        await drop.add_reaction(CARD_EMOJIS[index])
        next_grab[client.user.id] = now + 30 * 60
        logger.info(f'{client.user.name} grabbed card {index + 1} from drop {message.id}')
    except Exception:
        claimed.discard(message.id)
        logger.exception(f'Failed to grab card {index + 1} from drop {message.id}')


def reload():
    if loop and loop.is_running():
        asyncio.run_coroutine_threadsafe(_reload(), loop).result(timeout=60)


async def _reload():
    await _stop_macro()
    await asyncio.gather(*(client.close_runtime() for client in clients), return_exceptions=True)
    clients.clear()
    claimed.clear()
    processing.clear()
    next_grab.clear()
    await _start_accounts()


def shutdown():
    global loop, thread
    if not loop:
        return
    if loop.is_running():
        try:
            asyncio.run_coroutine_threadsafe(_close_all(), loop).result(timeout=20)
        except Exception:
            logger.exception('Karuta shutdown failed')
        loop.call_soon_threadsafe(loop.stop)
    if thread:
        thread.join(timeout=10)
    clients.clear()
    loop = None
    thread = None


async def _close_all():
    await _stop_macro()
    await asyncio.gather(*(client.close_runtime() for client in clients), return_exceptions=True)
