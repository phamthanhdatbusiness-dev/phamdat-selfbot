import asyncio
import random
import re
import time

import discord

from modules.bots.karuta import ocr
from modules.bots.karuta.defaults import KARUTA_DEFAULT_CONFIG
from modules.bots.karuta.filter import (
    cards_from_message, normalize_name, parse_multi_wishes, parse_wishes,
)
from modules.utils.data_store import deep_merge, read_lines
from modules.utils.logger import get_logger


class KarutaClient(discord.Client):
    BOT_ID = 646937666251915264

    def __init__(self, token, config, runtime):
        super().__init__(chunk_guilds_at_startup=False)
        self.token = token
        self.config = deep_merge(KARUTA_DEFAULT_CONFIG, config)
        self.runtime = runtime
        self.bot_name = 'karuta'
        self.logger = get_logger('karuta')
        self.karuta = None
        self.spam_channel = None
        self.drop_channel = None
        self.macro_enabled = False
        self._spam_task = None
        self._last_lu = 0.0
        self.messages = [
            message for message in read_lines('assets/messages.txt')
            if not message.lstrip().startswith(('$', ';', '!', 'k!'))
        ]

    async def on_ready(self):
        self.logger = get_logger(self.user.name)
        self.karuta = self.get_user(self.BOT_ID)
        if not self.karuta:
            self.logger.critical('Karuta bot not found, ensure the account shares a server with Karuta')
            return
        self.spam_channel = self.get_channel(int(self.config['spam_channel_id'] or 0))
        self.drop_channel = self.get_channel(int(self.config['drop_channel_id'] or 0))
        if not self.spam_channel or not self.drop_channel:
            self.logger.error('Karuta spam_channel_id or drop_channel_id is not available')
            return
        guild_id = int(self.config['guild_id'] or 0)
        if guild_id and (self.spam_channel.guild.id != guild_id or self.drop_channel.guild.id != guild_id):
            self.logger.error('Karuta channels do not belong to guild_id')
            self.spam_channel = self.drop_channel = None
            return
        self.logger.info(f'Karuta ready in #{self.drop_channel} ({self.drop_channel.id})')
        if self.macro_enabled:
            self._launch_spam()

    async def on_message(self, message):
        if message.author.id == self.BOT_ID:
            await self.runtime.handle_drop(self, message)
        else:
            await self.runtime.handle_companion(message)

    async def read_cards(self, message, deadline):
        cards = cards_from_message(message)
        if cards:
            return cards
        count = self.runtime.drop_size(message)
        if not count:
            return []
        image_url = next((attachment.url for attachment in getattr(message, 'attachments', None) or ()), '')
        if not image_url:
            for embed in getattr(message, 'embeds', None) or ():
                image = getattr(embed, 'image', None)
                image_url = getattr(image, 'url', None) or getattr(image, 'proxy_url', None)
                if image_url:
                    break
        if not image_url:
            return []
        return await ocr.parse_image(image_url, count, deadline)

    async def lookup_wishes(self, card, deadline):
        while self.macro_enabled and time.monotonic() < deadline:
            wait = max(0, 11 - (time.monotonic() - self._last_lu))
            if time.monotonic() + wait >= deadline:
                return None
            if wait:
                await asyncio.sleep(wait)
            command = await self.drop_channel.send(f"{self.config['prefix']}lu {card['name']}")
            self._last_lu = time.monotonic()

            def is_response(message):
                if message.author.id != self.BOT_ID or message.channel.id != self.drop_channel.id or message.id <= command.id:
                    return False
                text = self.runtime.message_text(message)
                lowered = text.casefold()
                if not any(marker in lowered for marker in (
                    'wishlisted', 'could not be found', 'please select a character', 'cannot use this command',
                )) and not re.search(r'`\d+`\.\s*`♡\d+`', text):
                    return False
                reference = getattr(message, 'reference', None)
                reference_id = getattr(reference, 'message_id', None)
                if reference_id is not None:
                    return reference_id == command.id
                mentioned = any(user.id == self.user.id for user in getattr(message, 'mentions', None) or ())
                interaction = getattr(message, 'interaction', None)
                actor = getattr(interaction, 'user', None)
                return mentioned or getattr(actor, 'id', None) == self.user.id

            try:
                response = await self.wait_for(
                    'message', check=is_response,
                    timeout=min(15, max(0.1, deadline - time.monotonic())),
                )
            except asyncio.TimeoutError:
                return None
            text = self.runtime.message_text(response)
            cooldown = re.search(
                r'cannot use (?:that|this) command(?:\s+for(?:\s+another)?\s+(\d+)\s*(?:seconds?|secs?|s))?',
                text, re.I,
            )
            if cooldown:
                seconds = int(cooldown.group(1) or 11) + 1
                self._last_lu = time.monotonic() + seconds - 11
                continue
            if 'could not be found' in text.casefold():
                return None
            wishes = parse_multi_wishes(response, card)
            if wishes is not None:
                return wishes
            wishes = parse_wishes(response)
            if wishes is not None and normalize_name(card['name']) in normalize_name(text):
                return wishes
            return None
        return None

    async def start_macro(self):
        self.macro_enabled = True
        self._launch_spam()
        self.logger.info('Karuta macro started')

    def _launch_spam(self):
        if not self.spam_channel or not self.user:
            return
        if self._spam_task is None or self._spam_task.done():
            self._spam_task = asyncio.create_task(self._spam(), name=f'karuta-spam-{self.user.id}')

    async def stop_macro(self):
        self.macro_enabled = False
        if self._spam_task:
            self._spam_task.cancel()
            await asyncio.gather(self._spam_task, return_exceptions=True)
            self._spam_task = None
        self.logger.info('Karuta macro stopped')

    async def _spam(self):
        try:
            while self.macro_enabled:
                if self.spam_channel and self.messages:
                    await self.spam_channel.send(random.choice(self.messages))
                cooldown = self.config['spam']['cooldown']
                await asyncio.sleep(random.uniform(float(cooldown['min']), float(cooldown['max'])))
        except asyncio.CancelledError:
            pass

    async def drop(self):
        if self.macro_enabled and self.drop_channel:
            await self.drop_channel.send(f"{self.config['prefix']}drop")
            self.logger.info(f"Sent {self.config['prefix']}drop")

    async def close_runtime(self):
        await self.stop_macro()
        if not self.is_closed():
            await self.close()
