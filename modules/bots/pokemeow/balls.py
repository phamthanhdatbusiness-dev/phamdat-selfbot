import re
import unicodedata

from modules.utils.component import Component


BALLS = ('pokeball', 'greatball', 'ultraball', 'premierball', 'masterball', 'diveball', 'beastball')
BALL_CODES = {
    'pokeball': 'pb',
    'greatball': 'gb',
    'ultraball': 'ub',
    'premierball': 'prb',
    'masterball': 'mb',
    'diveball': 'db',
    'beastball': 'bb',
}
BALL_NAMES = {code: name for name, code in BALL_CODES.items()}
RARITIES = (
    'shiny full-odds', 'shiny event', 'super rare', 'legendary', 'mythical',
    'golden', 'shiny', 'uncommon', 'rare', 'event', 'common',
)
BALL_WORDS = {
    'pokeball': ('poke', 'ball'),
    'greatball': ('great', 'ball'),
    'ultraball': ('ultra', 'ball'),
    'premierball': ('premier', 'ball'),
    'masterball': ('master', 'ball'),
    'diveball': ('dive', 'ball'),
    'beastball': ('beast', 'ball'),
}


def normalize(value):
    text = unicodedata.normalize('NFKD', str(value or ''))
    text = ''.join(char for char in text if not unicodedata.combining(char))
    return re.sub(r'[^a-z0-9]+', ' ', text.casefold()).strip()


def compact(value):
    return normalize(value).replace(' ', '')


def normalize_ball(value):
    value = compact(value)
    if value in BALL_NAMES:
        return BALL_NAMES[value]
    return next((ball for ball in BALLS if compact(ball) == value), '')


def message_text(message):
    text = [getattr(message, 'content', '') or '']
    for embed in getattr(message, 'embeds', None) or ():
        text.extend((
            getattr(embed, 'title', '') or '',
            getattr(embed, 'description', '') or '',
            getattr(getattr(embed, 'footer', None), 'text', '') or '',
        ))
        for field in getattr(embed, 'fields', None) or ():
            text.extend((getattr(field, 'name', '') or '', getattr(field, 'value', '') or ''))
    text.extend(Component.text(component) for component in getattr(message, 'components', None) or ())
    return '\n'.join(part for part in text if part)


def _lookup(mapping, key):
    target = normalize(key)
    for name, value in (mapping or {}).items():
        if normalize(name) == target:
            return value
    return None


def spawn_info(message):
    text = message_text(message)
    plain = re.sub(r'[*_`~]', '', text)
    plain = re.sub(r'<a?:[^>]+>\s*', '', plain)
    match = re.search(r'\b(?:found|fished)\s+(?:a\s+)?(?:wild\s+)?([^!?\n(]+)', plain, re.I)
    name = re.sub(r'\s+', ' ', match.group(1)).strip(' .:-') if match else ''
    normalized = normalize(text)
    rarity = next((rarity for rarity in RARITIES if re.search(
        rf'(?<![a-z0-9]){"\\s+".join(map(re.escape, normalize(rarity).split()))}(?![a-z0-9])', normalized,
    )), 'unknown')
    return name, rarity


def select_ball(config, name, rarity):
    selected = _lookup(config.get('pokemon'), name)
    selected = selected or _lookup(config.get('rarity'), rarity) or _lookup(config.get('rarity'), 'unknown')
    return normalize_ball(selected or 'ultraball')


def buy_amount(config, ball):
    target = normalize_ball(ball)
    value = next((
        amount for name, amount in (config.get('buy') or {}).items()
        if normalize_ball(name) == target
    ), None)
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def ball_button(message, ball, fishing=False):
    target = normalize_ball(ball)
    if not target:
        return None
    code = BALL_CODES[target]
    label_matches = []
    for button in Component.buttons(message):
        if getattr(button, 'disabled', False):
            continue
        custom_id = str(getattr(button, 'custom_id', '') or '')
        custom = normalize(custom_id)
        if 'cast' in custom or (not fishing and re.search(r'(?<![a-z0-9])fish(?![a-z0-9])', custom)):
            continue
        compact_id = compact(custom_id)
        ball_id = re.search(
            rf'(?:select|use|catchpokemon\d*)?{re.escape(code)}\d*$', compact_id,
        )
        if (
            re.search(rf'(?<![a-z]){re.escape(code)}(?![a-z])', custom)
            or ball_id
            or compact(target) in compact_id
        ):
            return button
        label_matches.append(button)
    return next((button for button in label_matches if target in compact(getattr(button, 'label', '') or '')), None)


def cast_button(message):
    for button in Component.buttons(message):
        if getattr(button, 'disabled', False):
            continue
        values = ' '.join(str(getattr(button, name, '') or '') for name in ('custom_id', 'label', 'emoji'))
        if 'cast' in normalize(values) or '🎣' in values:
            return button
    return None


def empty_stock(message):
    """Return reported ball inventories that have reached exactly zero."""
    text = normalize(message_text(message))
    if not any(marker in text for marker in ('you caught', 'broke out', 'got away', 'escaped')):
        return set()
    found = set()
    for ball, words in BALL_WORDS.items():
        label = r'\s*'.join(map(re.escape, words))
        match = re.search(rf'\b{label}s?\b\s*[:x-]?\s*([\d,]+)', text)
        if match and int(match.group(1).replace(',', '')) == 0:
            found.add(ball)
    return found
