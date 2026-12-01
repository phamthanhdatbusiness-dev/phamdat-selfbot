import asyncio

import aiohttp

from modules.bots.pokemeow import balls, solver
from modules.utils import cache, ws
from modules.utils import captcha as captcha_store


class Captcha:
    @staticmethod
    def _image(message):
        attachment = next(iter(getattr(message, 'attachments', None) or ()), None)
        if attachment:
            return attachment.url, attachment
        for embed in getattr(message, 'embeds', None) or ():
            image = getattr(embed, 'image', None)
            url = getattr(image, 'url', None) or getattr(image, 'proxy_url', None)
            if url:
                return url, None
        return '', None

    @staticmethod
    def _targets(client, message):
        user = client.user
        if not user:
            return False
        interaction = getattr(message, 'interaction', None)
        if getattr(getattr(interaction, 'user', None), 'id', None) == user.id:
            return True
        if any(getattr(member, 'id', None) == user.id for member in getattr(message, 'mentions', None) or ()):
            return True
        reference = getattr(message, 'reference', None)
        author = getattr(getattr(reference, 'resolved', None), 'author', None)
        author = author or getattr(getattr(reference, 'referenced_message', None), 'author', None)
        return getattr(author, 'id', None) == user.id

    @staticmethod
    def _looks_like_captcha(text):
        return any(phrase in text for phrase in (
            'need help with your captcha', 'wild captcha', 'captcha appeared',
        ))

    @staticmethod
    def _attempt_limit(client):
        value = client.config['captcha'].get('attempt', client.config['captcha'].get('attempts', 4))
        try:
            return max(1, int(value))
        except (TypeError, ValueError):
            return 4

    @staticmethod
    async def inspect(client, message):
        text = balls.message_text(message).casefold()
        if client.captcha_pending:
            current = cache.get(client.bot_name, client.user.id)
            data = (current or {}).get('data') or {}
            same_channel = str(data.get('channel_id')) == str(message.channel.id)
            if not same_channel or not Captcha._targets(client, message):
                return False
            if 'you may continue playing' in text:
                await Captcha.clear(client)
                client.logger.info('PokéMeow captcha solved')
                return True
            image_url, attachment = Captcha._image(message)
            new_image = bool(image_url and image_url != data.get('image_url'))
            submitted = bool((current or {}).get('status') == 'submitted' or client._captcha_answer)
            if ('incorrect response' in text and (submitted or new_image)) or (Captcha._looks_like_captcha(text) and new_image):
                await Captcha._wrong(client, image_url, attachment)
                return True
            return Captcha._looks_like_captcha(text)

        if not Captcha._looks_like_captcha(text) or not Captcha._targets(client, message):
            return False
        image_url, attachment = Captcha._image(message)
        if not image_url:
            client.logger.warning('PokéMeow captcha has no image')
            return True
        client.captcha_pending = True
        client._captcha_attempts = 0
        client._captcha_answer = ''
        await captcha_store.publish(
            client,
            'image',
            message,
            {'render_type': 'image_input', 'image_url': image_url, 'message_id': str(message.id)},
            expires_in=90,
        )
        client.logger.warning('PokéMeow captcha detected')
        await Captcha._start_solver(client, image_url, attachment)
        return True

    @staticmethod
    async def _image_bytes(image_url, attachment):
        if attachment:
            return await attachment.read()
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            async with session.get(image_url) as response:
                response.raise_for_status()
                return await response.read()

    @staticmethod
    async def _start_solver(client, image_url, attachment):
        if not client.config['captcha'].get('solve') or client._captcha_attempts >= Captcha._attempt_limit(client):
            return
        task = client._captcha_task
        if task and not task.done():
            return
        client._captcha_task = asyncio.create_task(
            Captcha._solve_once(client, image_url, attachment),
            name=f'pokemeow-captcha-{client.user.id}',
        )

    @staticmethod
    async def _solve_once(client, image_url, attachment):
        try:
            client._captcha_attempts += 1
            answer = await solver.solve(await Captcha._image_bytes(image_url, attachment))
            current = cache.get(client.bot_name, client.user.id)
            if not client.captcha_pending or not current or current.get('data', {}).get('image_url') != image_url:
                return
            if not answer:
                client.logger.info('PokéMeow solver unavailable; waiting for website answer')
                return
            if answer in current.get('wrong_answers', []):
                client.logger.warning('PokéMeow solver repeated a known wrong answer')
                return
            await Captcha.submit(client, answer)
        except asyncio.CancelledError:
            raise
        except Exception:
            client.logger.exception('PokéMeow captcha solver failed')
        finally:
            client._captcha_task = None

    @staticmethod
    async def _wrong(client, image_url, attachment):
        current = cache.get(client.bot_name, client.user.id)
        if not current:
            return
        task = client._captcha_task
        if task and task is not asyncio.current_task() and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if client._captcha_answer:
            cache.add_wrong_answer(client.bot_name, client.user.id, client._captcha_answer)
        data = dict(current.get('data') or {})
        data['image_url'] = image_url or data.get('image_url')
        cache.update(client.bot_name, client.user.id, {'status': 'pending', 'answer': None, 'data': data})
        client._captcha_answer = ''
        ws.emit('captcha_update', {
            'id': current['id'], 'bot': client.bot_name, 'action': 'wrong',
        })
        client.logger.warning('PokéMeow captcha answer was incorrect')
        await Captcha._start_solver(client, data['image_url'], attachment)

    @staticmethod
    async def submit(client, answer):
        answer = str(answer or '').strip()
        captcha = cache.get(client.bot_name, client.user.id)
        if not captcha or not client.captcha_pending or not answer or client._captcha_answer:
            return False
        if answer in captcha.get('wrong_answers', []):
            return False
        channel = client.get_channel(int(captcha['channel_id']))
        if channel is None:
            client.logger.warning('Captcha channel is unavailable')
            return False
        try:
            await channel.send(answer)
        except Exception:
            client.logger.exception('PokéMeow captcha submission failed')
            return False
        client._captcha_answer = answer
        cache.update(client.bot_name, client.user.id, {'answer': answer, 'status': 'submitted'})
        client.logger.info('Submitted PokéMeow captcha answer')
        return True

    @staticmethod
    async def resume(client):
        captcha = cache.get(client.bot_name, client.user.id)
        if not captcha:
            return
        client.captcha_pending = True
        client._captcha_answer = ''
        client._captcha_attempts = 0
        if captcha.get('status') in {'submitted', 'solved'} and captcha.get('answer'):
            await Captcha.submit(client, captcha['answer'])
            return
        data = captcha.get('data') or {}
        await Captcha._start_solver(client, data.get('image_url', ''), None)

    @staticmethod
    async def clear(client):
        await Captcha.detach(client)
        captcha_store.clear(client)

    @staticmethod
    async def detach(client):
        task = client._captcha_task
        if task and task is not asyncio.current_task() and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        client._captcha_task = None
        client._captcha_answer = ''
        client._captcha_attempts = 0
        client.captcha_pending = False
