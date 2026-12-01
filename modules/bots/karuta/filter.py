import re


CARD_EMOJIS = tuple(f'{number}\ufe0f\u20e3' for number in range(1, 10))


def message_text(message):
    parts = [getattr(message, 'content', '') or '']
    for embed in getattr(message, 'embeds', None) or ():
        parts.extend((getattr(embed, 'title', '') or '', getattr(embed, 'description', '') or ''))
        for field in getattr(embed, 'fields', None) or ():
            parts.extend((getattr(field, 'name', '') or '', getattr(field, 'value', '') or ''))
    return '\n'.join(part for part in parts if part)


def drop_size(message):
    match = re.search(r'is dropping\s+\*{0,2}(\d+)\*{0,2}\s+cards?', message_text(message), re.I)
    if not match:
        return 0
    count = int(match.group(1))
    return count if 1 <= count <= len(CARD_EMOJIS) else 0


def companion_indices(message, emojis):
    reference = getattr(message, 'reference', None)
    if not getattr(reference, 'message_id', None):
        return []
    names = {str(value).strip(':').casefold() for value in (emojis or ())}
    text = message_text(message)
    result = []
    for match in re.finditer(r'<a?:(no_(\d+)):\d+>|(?<!\w):?(no_(\d+)):(?!\w)', text, re.I):
        name = (match.group(1) or match.group(3)).casefold()
        number = int(match.group(2) or match.group(4))
        if (not names or name in names) and 1 <= number <= len(CARD_EMOJIS):
            result.append(number - 1)
    return list(dict.fromkeys(result))


def normalize_name(value):
    return re.sub(r'[^a-z0-9]', '', str(value or '').casefold())


def parse_print(value):
    match = re.search(r'([\d,.]+)\s*[·•.\-]\s*\d', str(value or ''))
    if not match:
        return None
    number = re.sub(r'[,.]', '', match.group(1))
    return int(number) if number.isdigit() else None


def cards_from_message(message):
    cards = []
    for embed in getattr(message, 'embeds', None) or ():
        fields = getattr(embed, 'fields', None) or ()
        if fields:
            names = [str(field.name or '').strip() for field in fields]
            values = [str(field.value or '') for field in fields]
        else:
            description = str(getattr(embed, 'description', '') or '')
            title = str(getattr(embed, 'title', '') or '')
            names = [name.strip() for name in re.findall(r'\*\*(.+?)\*\*', description)]
            if not names and title:
                names = [title]
            values = [match.group() for match in re.finditer(r'[\d,.]+\s*[·•.\-]\s*\d+', description)]
        for index, name in enumerate(names):
            print_number = parse_print(values[index]) if index < len(values) else None
            if not print_number:
                continue
            value = values[index] if index < len(values) else ''
            series_match = re.search(r'(?:series)\s*[:|]\s*([^\n|#]+)', value, re.I)
            cards.append({
                'index': len(cards),
                'name': name,
                'series': series_match.group(1).strip() if series_match else None,
                'print': print_number,
                'wishes': None,
            })
    if cards and all(card['index'] == index for index, card in enumerate(cards)):
        return cards
    return []


def select_explicit(cards, config):
    names = {normalize_name(name) for name in config.get('names', [])}
    series = {normalize_name(value) for value in config.get('series', [])}
    if names or series:
        match = next((card for card in cards if (
            normalize_name(card['name']) in names
            or normalize_name(card.get('series')) in series
        )), None)
        if match:
            return match['index']
    try:
        max_print = int(config.get('max_print') or 0)
    except (TypeError, ValueError):
        max_print = 0
    if max_print:
        match = next((card for card in cards if card['print'] <= max_print), None)
        if match:
            return match['index']
    return None


def urgent_index(cards, threshold):
    try:
        threshold = int(threshold)
    except (TypeError, ValueError):
        return None
    urgent = [card for card in cards if 0 < card.get('print', 0) < threshold]
    if not urgent:
        return None
    return min(urgent, key=lambda card: card['print'])['index']


def parse_wishes(message):
    if not message:
        return None
    text = message_text(message).replace('**', '')
    match = re.search(r'Wishlisted\s*[·:\-]?\s*([\d,]+)', text, re.I)
    return int(match.group(1).replace(',', '')) if match else None


def parse_multi_wishes(message, card):
    if not message:
        return None
    entries = []
    for line in message_text(message).splitlines():
        line = line.strip().replace('•', '·').replace('∙', '·')
        match = re.match(r'`?(\d+)`?\.\s*`?♡([\d,]+)`?\s*[·\-]\s*(.+)', line)
        if not match:
            continue
        parts = [part.strip() for part in re.split(r'\s*·\s*', match.group(3))]
        entries.append({
            'wishes': int(match.group(2).replace(',', '')),
            'series': parts[0] if len(parts) > 1 else '',
            'name': parts[-1],
        })
    if not entries:
        return None
    target_name = normalize_name(card.get('name'))
    exact = [entry for entry in entries if normalize_name(entry['name']) == target_name]
    if len(exact) == 1:
        return exact[0]['wishes']
    hints = set(re.findall(r'\w+', str(card.get('series') or '').casefold()))
    scored = [
        (len(hints & set(re.findall(r'\w+', entry['series'].casefold()))), entry)
        for entry in entries
    ]
    best = max((score for score, _ in scored), default=0)
    matches = [entry for score, entry in scored if score == best]
    return matches[0]['wishes'] if best and len(matches) == 1 else None


def pick_best(cards, config):
    valid = [card for card in cards if isinstance(card.get('print'), int) and 0 < card['print'] < 100000]
    if not valid:
        return None, None
    max_print = max(card['print'] for card in valid)
    max_wishes = max((card.get('wishes') or 0) for card in valid) or 1
    try:
        print_weight = max(0.0, float(config.get('print_weight', 0.5)))
        wishes_weight = max(0.0, float(config.get('wishes_weight', 0.5)))
        unknown_wishes = max(0.0, min(1.0, float(config.get('unknown_wishes_score', 0))))
        minimum = float(config.get('min_score', 0))
    except (TypeError, ValueError):
        print_weight, wishes_weight, unknown_wishes, minimum = 0.5, 0.5, 0.0, 0.0
    total = print_weight + wishes_weight or 1.0
    ranked = []
    for card in valid:
        wishes = card.get('wishes')
        wish_score = wishes / max_wishes if isinstance(wishes, int) else unknown_wishes
        score = (
            print_weight * (1 - card['print'] / max_print)
            + wishes_weight * wish_score
        ) / total
        ranked.append((score, -card['index'], card['index']))
    score, _, index = max(ranked)
    return (index, score) if score >= minimum else (None, score)
