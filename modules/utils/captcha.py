import random
import time

from modules.utils import cache, ws
from modules.utils.data_store import read_json
from modules.utils.webhook import DiscordWebhook


async def publish(client, captcha_type, message, data, expires_in=600, message_url=None):
    user = client.user
    now = time.time()
    avatar = str(user.avatar.url) if user.avatar else f'https://cdn.discordapp.com/embed/avatars/{random.randint(0, 5)}.png'
    captcha = {
        'id': f'{client.bot_name}_{user.id}',
        'user_id': str(user.id),
        'display_name': user.display_name,
        'username': str(user.name),
        'avatar_url': avatar,
        'bot': client.bot_name,
        'type': captcha_type,
        'status': 'pending',
        'answer': None,
        'data': data,
        'message_url': message_url or message.jump_url,
        'channel_id': str(message.channel.id),
        'created_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now)),
        'expires_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now + expires_in)),
        'wrong_answers': [],
    }
    cache.add(client.bot_name, user.id, captcha)
    ws.emit('captcha_new', captcha)
    ws.emit('captcha_count', {'count': cache.count()})
    ws.emit('notification', {
        'title': f'Captcha [{client.bot_name}] - {user.display_name}',
        'body': f'{captcha_type} captcha detected',
        'tag': f'captcha-{client.bot_name}-{user.id}',
    })
    client.logger.warning(f'{captcha_type} captcha sent to website')

    webhook = (read_json('data/settings.json', {}) or {}).get('discord_webhook')
    if webhook:
        await DiscordWebhook.send(
            webhook_url=webhook.get('url', ''),
            user_name=user.display_name,
            user_avatar=avatar,
            content=webhook.get('content', '@everyone @here'),
            title='CAPTCHA DETECTED',
            description=captcha['message_url'],
        )
    return captcha


def clear(client):
    cache.remove(client.bot_name, client.user.id)
    ws.emit('captcha_update', {'id': f'{client.bot_name}_{client.user.id}', 'bot': client.bot_name, 'action': 'solved'})
    ws.emit('captcha_count', {'count': cache.count()})
