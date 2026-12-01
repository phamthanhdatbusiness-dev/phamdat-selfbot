from pathlib import Path


DATA_DIR = Path('data')

LEGACY_FILES = {
    'owo.json': 'bots/owo.json',
    'quest.txt': 'extensions/quest.txt',
    'topgg.txt': 'extensions/topgg.txt',
}

FILES = {
    'bots/owo.json': '{}\n',
    'bots/pokemeow.json': '{}\n',
    'bots/karuta.txt': '# One Discord token per line\n',
    'bots/karuta.json': '{}\n',
    'extensions/quest.txt': '# One Discord token per line\n',
    'extensions/topgg.txt': '# TOKEN BOT_ID\n',
    'caches.json': '{\n    "captchas": {}\n}\n',
    'settings.json': '{}\n',
}


def prepare_data():
    DATA_DIR.mkdir(exist_ok=True)
    for name in ('bots', 'extensions'):
        (DATA_DIR / name).mkdir(exist_ok=True)

    for old_name, new_name in LEGACY_FILES.items():
        old_path = DATA_DIR / old_name
        new_path = DATA_DIR / new_name
        if old_path.exists() and not new_path.exists():
            old_path.replace(new_path)

    for name, content in FILES.items():
        path = DATA_DIR / name
        if not path.exists():
            path.write_text(content, encoding='utf-8')
