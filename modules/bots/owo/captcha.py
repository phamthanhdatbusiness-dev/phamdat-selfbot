import asyncio
import io
import re

import aiohttp
from PIL import Image

from modules.utils import cache, ws
from modules.utils import captcha as captcha_store
from modules.utils.logger import get_logger
from modules.bots.owo.oauth import CaptchaSolver

logger = get_logger('owo_captcha')


class Captcha:
    @staticmethod
    async def get_image_height(attachment):
        if attachment.height is not None:
            return attachment.height
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
                async with session.get(attachment.url) as resp:
                    data = await resp.read()
                    return Image.open(io.BytesIO(data)).height
        except Exception:
            return 0

    @staticmethod
    async def send_captcha(client, captcha_type, message, data, expires_in=600):
        await captcha_store.publish(client, captcha_type, message, data, expires_in, message.jump_url)

    @staticmethod
    async def detect(client, message):
        if not client.owo_bot:
            return

        content = message.content
        is_owo = message.author.id == client.owo_bot.id

        if client.captcha_pending and is_owo:
            is_dm = client.owo_bot.dm_channel and message.channel.id == client.owo_bot.dm_channel.id
            if is_dm:
                if client.message_contains(message.content, any_of=['\U0001f44d', 'thumbsup']):
                    await Captcha.mark_solved(client)
                    return

                if '\U0001f6ab' in content and client._current_captcha_id:
                    cache.add_wrong_answer(client.bot_name, client.user.id, client._current_answer)
                    cache.update(client.bot_name, client.user.id, {'status': 'pending', 'answer': None})
                    ws.emit('captcha_update', {'id': f'{client.bot_name}_{client.user.id}', 'bot': client.bot_name, 'action': 'wrong'})
                    client._current_captcha_id = None
                    client._current_answer = ''
                    client.logger.info('Wrong answer recorded')
                    return

        if client.captcha_pending or not is_owo:
            return

        clean = re.sub(r'[^0-9a-zA-Z]', '', content)
        is_dm = client.owo_bot.dm_channel and message.channel.id == client.owo_bot.dm_channel.id

        is_image = (
            message.attachments
            and await Captcha.get_image_height(message.attachments[0]) <= 100
            and (is_dm or f'**\u26a0\ufe0f | {client.user.name}**' in content)
        )

        is_hcaptcha = (
            client.user.mention in content
            and hasattr(message, 'components') and message.components
            and any(
                'verify' in getattr(child, 'label', '').lower()
                for row in message.components
                for child in getattr(row, 'children', [])
            )
        )

        if not (is_image or is_hcaptcha):
            return

        client.captcha_pending = True

        if is_image:
            await Captcha.handle_image(client, message, clean)
        elif is_hcaptcha:
            await Captcha.handle_hcaptcha(client, message)

    @staticmethod
    async def handle_image(client, message, clean):
        client.logger.warning('Image captcha detected')
        image_url = message.attachments[0].url if message.attachments else None
        idx = clean.find('letter')
        length = clean[idx - 1] if idx > 0 else '?'

        await Captcha.send_captcha(
            client, 'image', message,
            {'render_type': 'image_input', 'image_url': image_url, 'length': length},
        )

    @staticmethod
    async def handle_hcaptcha(client, message):
        client.logger.warning('hCaptcha detected')
        await Captcha.send_captcha(
            client, 'hcaptcha', message,
            {'render_type': 'widget', 'widget_provider': 'hcaptcha', 'sitekey': 'a6a1d5ce-612d-472d-8e37-7601408fbc09'},
        )

    @staticmethod
    async def mark_solved(client):
        client.captcha_pending = False
        client._current_captcha_id = None
        client._current_answer = ''
        captcha_store.clear(client)
        client.logger.info('Captcha solved, resuming')

    @staticmethod
    async def process_pending(client):
        pending = cache.list(client.bot_name)
        account_pending = [c for c in pending if str(c.get('user_id', '')) == str(client.user.id)]
        if not account_pending:
            return

        client.captcha_pending = True
        client.logger.warning('Has pending captcha')

        for captcha in account_pending:
            if captcha.get('status') == 'solved' and captcha.get('answer'):
                ok = await Captcha.handle_web_solve(client, captcha, captcha.get('answer'))
                if ok:
                    cache.remove(client.bot_name, client.user.id)

    @staticmethod
    async def handle_web_solve(client, captcha, answer=None):
        captcha_type = captcha.get('type', 'unknown')

        if captcha_type == 'image' and answer:
            try:
                wrong = cache.get_wrong_answers(client.bot_name, client.user.id)
                if answer in wrong:
                    client.logger.warning('Answer already known as wrong, skipping')
                    return False

                client._current_captcha_id = captcha.get('id')
                client._current_answer = answer

                if client.owo_bot and client.owo_bot.dm_channel:
                    await client.owo_bot.dm_channel.send(answer)
                    client.logger.info('Sent image captcha answer')
                    return True
                client.logger.error('OWO DM channel not ready')
            except Exception:
                client.logger.exception('Failed to send image captcha answer')
            return False

        if captcha_type == 'hcaptcha' and answer:
            client.logger.info('hCaptcha token received, attempting to verify')
            solver = CaptchaSolver(client.token, client.owo_bot.id)

            for attempt in range(3):
                oauth_session = await solver.get_oauth()
                if not oauth_session:
                    client.logger.warning(f'OAuth attempt {attempt + 1}/3 failed')
                    if attempt < 2:
                        await asyncio.sleep(5 * (attempt + 1))
                    continue

                try:
                    success = await solver.verify_captcha(oauth_session, answer)
                except Exception:
                    client.logger.exception('hCaptcha verification error')
                    success = False
                finally:
                    await oauth_session.close()

                if success:
                    client.logger.info('hCaptcha verified via owobot.com')
                    return True

                client.logger.warning(f'Verification attempt {attempt + 1}/3 failed')
                if attempt < 2:
                    await asyncio.sleep(3)

            client.logger.error('hCaptcha verification failed after all retries')
            await solver.reset_hcaptcha()
            cache.update(client.bot_name, client.user.id, {'status': 'pending', 'answer': None})
            ws.emit('captcha_update', {'id': f'{client.bot_name}_{client.user.id}', 'bot': client.bot_name, 'action': 'failed'})
            return False

        client.logger.error(f'Unsupported captcha: type={captcha_type}')
        return False

    @staticmethod
    async def handle_web_delete(client):
        client.captcha_pending = False
        client._current_captcha_id = None
        client._current_answer = ''
        client.logger.info('Captcha cleared, resuming')
        return True
