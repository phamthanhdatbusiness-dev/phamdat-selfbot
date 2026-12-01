import asyncio
import random
import time

import discord

from modules.bots.owo.daily import Daily
from modules.bots.pokemeow import balls
from modules.bots.pokemeow.captcha import Captcha
from modules.bots.pokemeow.defaults import POKEMEOW_DEFAULT_CONFIG
from modules.utils.data_store import deep_merge
from modules.utils.logger import get_logger


HUNT_INTERACTIONS = {'p', 'poke', 'hunt', 'pokemon'}
FISH_INTERACTIONS = {'f', 'fish', 'fish spawn'}
CATCHBOT_INTERACTIONS = {'cb', 'catchbot'}


class PokeMeowClient(discord.Client):
    BOT_ID = 664508672713424926

    def __init__(self, token, config):
        super().__init__(chunk_guilds_at_startup=False)
        self.token = token
        self.config = deep_merge(POKEMEOW_DEFAULT_CONFIG, config)
        captcha_config = config.get('captcha', {}) if isinstance(config, dict) else {}
        if isinstance(captcha_config, dict) and 'attempt' not in captcha_config and 'attempts' in captcha_config:
            self.config['captcha']['attempt'] = captcha_config['attempts']
        self.prefix = self.config['prefix']
        self.bot_name = 'pokemeow'
        self.logger = get_logger('pokemeow')
        self.pokemeow = None
        self.channels_ready = []
        self.current_channel = None
        self.current_channel_id = None
        self.macro_enabled = False
        self.captcha_pending = False
        self._tasks = []
        self._action_lock = asyncio.Lock()
        self._channel_at = 0
        self._pending_hunt = None
        self._pending_fish = None
        self._pending_catchbot = None
        self._fish_casts = set()
        self._fish_results = set()
        self._stock_seen = set()
        self._captcha_task = None
        self._captcha_attempts = 0
        self._captcha_answer = ''

    def can_run(self):
        return self.macro_enabled and not self.captcha_pending and self.current_channel is not None

    async def on_ready(self):
        self.logger = get_logger(self.user.name)
        self.pokemeow = self.get_user(self.BOT_ID)
        if not self.pokemeow:
            self.logger.critical('PokéMeow bot not found; the account must share a server with it')
            return
        self._load_channels()
        await Captcha.resume(self)
        if self.current_channel:
            self.logger.info(f'PokéMeow ready in #{self.current_channel} ({self.current_channel_id})')
        if self.macro_enabled:
            self._launch_tasks()

    def _load_channels(self):
        values = self.config['channel'].get('ids', [])
        if isinstance(values, (str, int)):
            values = [values]
        self.channels_ready = []
        for value in values if isinstance(values, (list, tuple)) else ():
            try:
                channel = self.get_channel(int(value))
            except (TypeError, ValueError):
                continue
            if channel is not None:
                self.channels_ready.append(channel)
        if self.channels_ready:
            self.current_channel = random.choice(self.channels_ready)
            self.current_channel_id = self.current_channel.id
            self._schedule_channel_change()
        else:
            self.current_channel = None
            self.current_channel_id = None
            self.logger.error('No configured PokéMeow channel is available')

    def _schedule_channel_change(self):
        cooldown = self.config['channel']['cooldown']
        self._channel_at = time.monotonic() + random.uniform(float(cooldown['min']), float(cooldown['max']))

    def _launch_tasks(self):
        self._tasks = [task for task in self._tasks if not task.done()]
        if not self.can_run() or self._tasks:
            return
        if len(self.channels_ready) > 1:
            self._tasks.append(asyncio.create_task(self._channel_loop(), name='pokemeow-channel'))
        for name, command, seconds in (
            ('daily', 'daily', None),
            ('vote', 'vote', 12 * 60 * 60),
            ('catchbot', 'cb', 6 * 60 * 60),
        ):
            if self.config.get(name):
                self._tasks.append(asyncio.create_task(
                    self._periodic_loop(name, command, seconds), name=f'pokemeow-{name}',
                ))
        for name, command in (('hunt', 'p'), ('fish', 'f')):
            if self.config[name].get('enabled'):
                self._tasks.append(asyncio.create_task(
                    self._spawn_loop(name, command), name=f'pokemeow-{name}',
                ))

    async def start_macro(self):
        self.macro_enabled = True
        self._launch_tasks()
        self.logger.info('PokéMeow macro started')

    async def stop_macro(self):
        self.macro_enabled = False
        current = asyncio.current_task()
        tasks = [task for task in self._tasks if task is not current and not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks = []
        self._pending_hunt = None
        self._pending_fish = None
        self._pending_catchbot = None
        self._fish_casts.clear()
        self._fish_results.clear()
        self.logger.info('PokéMeow macro stopped')

    async def close_runtime(self):
        await self.stop_macro()
        await Captcha.detach(self)
        if not self.is_closed():
            await self.close()

    async def _send(self, command, channel=None):
        if not self.can_run():
            return None
        channel = channel or self.current_channel
        try:
            message = await channel.send(f'{self.prefix}{command}')
            self.logger.info(f'Sent {self.prefix}{command}')
            return message
        except Exception:
            self.logger.exception(f'PokéMeow command failed: {command}')
            return None

    async def _channel_loop(self):
        try:
            while self.macro_enabled:
                delay = max(0, self._channel_at - time.monotonic())
                await asyncio.sleep(delay)
                choices = [channel for channel in self.channels_ready if channel.id != self.current_channel_id]
                if choices:
                    self.current_channel = random.choice(choices)
                    self.current_channel_id = self.current_channel.id
                    self.logger.info(f'Changed to #{self.current_channel}')
                self._schedule_channel_change()
        except asyncio.CancelledError:
            pass

    async def _periodic_loop(self, name, command, seconds):
        try:
            while self.macro_enabled:
                sent = await self._send(command)
                if name == 'catchbot' and sent:
                    self._pending_catchbot = (sent.channel.id, sent.id, time.monotonic())
                if seconds is None:
                    wait = max(1, Daily.reset_at() - time.time())
                else:
                    wait = seconds
                await asyncio.sleep(wait)
        except asyncio.CancelledError:
            pass

    async def _spawn_loop(self, name, command):
        pending_attr = f'_pending_{name}'
        timeout = 45 if name == 'fish' else 20
        try:
            while self.macro_enabled:
                pending = getattr(self, pending_attr)
                if pending and time.monotonic() - pending[2] < timeout:
                    await asyncio.sleep(1)
                    continue
                setattr(self, pending_attr, None)
                sent = await self._send(command)
                if sent:
                    setattr(self, pending_attr, (sent.channel.id, sent.id, time.monotonic()))
                    cooldown = self.config[name]['cooldown']
                    await asyncio.sleep(random.uniform(float(cooldown['min']), float(cooldown['max'])))
                else:
                    await asyncio.sleep(1)
        except asyncio.CancelledError:
            pass

    @staticmethod
    def _reference_id(message):
        reference = getattr(message, 'reference', None)
        resolved = getattr(reference, 'resolved', None)
        return getattr(reference, 'message_id', None) or getattr(resolved, 'id', None)

    def _interaction_matches(self, message, names):
        interaction = getattr(message, 'interaction', None)
        user = getattr(interaction, 'user', None)
        name = str(getattr(interaction, 'name', '') or '').strip().casefold()
        return bool(self.user and user and user.id == self.user.id and name in names)

    def _from_command(self, message, pending, names):
        if not pending:
            return False
        channel_id, command_id, _ = pending
        if message.channel.id != channel_id or message.id <= command_id:
            return False
        reference = self._reference_id(message)
        return reference == command_id if reference else self._interaction_matches(message, names)

    def _belongs_to_self(self, message):
        if self._interaction_matches(message, HUNT_INTERACTIONS | FISH_INTERACTIONS | CATCHBOT_INTERACTIONS):
            return True
        if (
            self._from_command(message, self._pending_hunt, HUNT_INTERACTIONS)
            or self._from_command(message, self._pending_fish, FISH_INTERACTIONS)
            or self._from_command(message, self._pending_catchbot, CATCHBOT_INTERACTIONS)
        ):
            return True
        reference = getattr(message, 'reference', None)
        resolved = getattr(reference, 'resolved', None)
        return bool(self.user and getattr(getattr(resolved, 'author', None), 'id', None) == self.user.id)

    def _trim_seen(self, values):
        if len(values) > 500:
            values.clear()

    async def on_message(self, message):
        if message.author.id == self.BOT_ID:
            await self._process(message)

    async def on_message_edit(self, before, after):
        if after.author.id == self.BOT_ID:
            await self._process(after)

    async def _process(self, message):
        if await Captcha.inspect(self, message):
            return
        if not self.macro_enabled or self.captcha_pending:
            return
        await self._catchbot(message)
        await self._fish(message)
        await self._hunt(message)
        await self._buy_empty_balls(message)

    async def _catchbot(self, message):
        pending = self._pending_catchbot
        if not pending:
            return
        if time.monotonic() - pending[2] > 30:
            self._pending_catchbot = None
            return
        if not self._from_command(message, pending, CATCHBOT_INTERACTIONS):
            return
        text = balls.message_text(message).casefold()
        self._pending_catchbot = None
        if 'ready to hunt' in text:
            await self._send('cb run', message.channel)
        elif 'returned' in text:
            await self._send('cb', message.channel)

    async def _hunt(self, message):
        pending = self._pending_hunt
        if not pending:
            return
        if time.monotonic() - pending[2] > 20:
            self._pending_hunt = None
            return
        if not self._from_command(message, pending, HUNT_INTERACTIONS):
            return
        name, rarity = balls.spawn_info(message)
        if not name:
            return
        self._pending_hunt = None
        await self._throw_ball(message, balls.select_ball(self.config, name, rarity), fishing=False)

    async def _fish(self, message):
        pending = self._pending_fish
        if not pending:
            return
        if time.monotonic() - pending[2] > 60:
            self._pending_fish = None
            return
        if not self._from_command(message, pending, FISH_INTERACTIONS):
            if message.id not in self._fish_casts:
                return
        text = balls.message_text(message).casefold()
        if 'cast' in text and message.id not in self._fish_casts:
            button = balls.cast_button(message)
            if button is None:
                return
            try:
                await button.click()
                self._fish_casts.add(message.id)
                self._trim_seen(self._fish_casts)
            except Exception:
                self.logger.warning('PokéMeow fishing cast failed')
            return
        if message.id in self._fish_casts and message.id not in self._fish_results:
            name, rarity = balls.spawn_info(message)
            if name:
                self._fish_results.add(message.id)
                self._trim_seen(self._fish_results)
                self._pending_fish = None
                await self._throw_ball(message, balls.select_ball(self.config, name, rarity), fishing=True)

    async def _throw_ball(self, message, ball, fishing):
        async with self._action_lock:
            if not self.macro_enabled or self.captcha_pending:
                return
            button = balls.ball_button(message, ball, fishing)
            if button is None:
                amount = balls.buy_amount(self.config, ball)
                if amount:
                    await self._send(f'shop buy {balls.BALL_CODES[ball]} {amount}', message.channel)
                    self.logger.info(f'Bought {amount} {ball} after an unavailable ball button')
                else:
                    self.logger.warning(f'No usable {ball} button found for PokéMeow spawn')
                return
            try:
                await button.click()
                self.logger.info(f'Used {ball}')
            except discord.HTTPException:
                self.logger.warning(f'Could not use {ball}')

    async def _buy_empty_balls(self, message):
        if not self._belongs_to_self(message) or message.id in self._stock_seen:
            return
        empty = balls.empty_stock(message)
        if not empty:
            return
        self._stock_seen.add(message.id)
        self._trim_seen(self._stock_seen)
        for ball in sorted(empty):
            amount = balls.buy_amount(self.config, ball)
            if amount:
                await self._send(f'shop buy {balls.BALL_CODES[ball]} {amount}', message.channel)

