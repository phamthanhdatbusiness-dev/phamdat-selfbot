import asyncio
import io
import re
import threading
import time
from pathlib import Path

import aiohttp
import numpy as np
from PIL import Image

from modules.bots.karuta.filter import parse_print


MAX_CARD_COUNT = 9
_reader = None
_reader_lock = threading.Lock()
_inference_lock = threading.Lock()


def _get_reader():
    global _reader
    with _reader_lock:
        if _reader is None:
            import easyocr

            model_directory = Path('assets/models/easyocr')
            model_directory.mkdir(parents=True, exist_ok=True)
            _reader = easyocr.Reader(
                ['en'], gpu=False, verbose=False,
                model_storage_directory=str(model_directory),
            )
        return _reader


def _clean_name(value):
    name = re.sub(r'[^\x20-\x7E]', ' ', str(value or ''))
    name = re.sub(r'^[^A-Za-z0-9]+|[^A-Za-z0-9!?:.]+$', '', name)
    name = re.sub(r'\s+', ' ', name).strip()
    name = re.sub(r'([a-z])([A-Z])', r'\1 \2', name)
    name = re.sub(r'([A-Z])([A-Z][a-z])', r'\1 \2', name)
    return name[:1].upper() + name[1:]


def _read(reader, region, allowlist=None, deadline=None):
    with _inference_lock:
        if deadline and time.monotonic() >= deadline:
            raise TimeoutError('Karuta OCR deadline exceeded')
        return ' '.join(reader.readtext(
            np.asarray(region), detail=0, paragraph=True, allowlist=allowlist,
        ))


def _parse(image_bytes, count, deadline):
    with Image.open(io.BytesIO(image_bytes)) as source:
        image = source.convert('RGB')
    try:
        width, height = image.size
        count = int(count)
        if not 1 <= count <= MAX_CARD_COUNT:
            raise ValueError('Karuta card count exceeds supported reactions')
        card_width = width // count
        reader = _get_reader()
        cards = []
        for index in range(count):
            if time.monotonic() >= deadline:
                raise TimeoutError('Karuta OCR deadline exceeded')
            card = image.crop((index * card_width, 0, (index + 1) * card_width, height))
            regions = (
                card.crop((0, int(height * 0.12), card_width, int(height * 0.26))),
                card.crop((0, int(height * 0.76), card_width, int(height * 0.89))),
                card.crop((0, int(height * 0.87), card_width, int(height * 0.94))),
            )
            prepared = []
            try:
                for region_index, region in enumerate(regions):
                    if region_index < 2:
                        trim = int(region.width * 0.18)
                        crop = region.crop((trim, 0, region.width - trim, region.height))
                    else:
                        crop = region.crop((int(region.width * 0.25), 0, region.width - int(region.width * 0.05), region.height))
                    try:
                        prepared.append(crop.resize(
                            (crop.width * 3, crop.height * 3), Image.Resampling.LANCZOS,
                        ))
                    finally:
                        crop.close()
                raw_name = _read(reader, prepared[0], deadline=deadline)
                raw_series = _read(reader, prepared[1], deadline=deadline)
                raw_print = _read(
                    reader, prepared[2], allowlist='0123456789.,:;/ ·•∙-', deadline=deadline,
                )
            finally:
                for region in prepared + regions:
                    region.close()
                card.close()

            raw_print = raw_print.replace('O', '0').replace('o', '0').replace('l', '1')
            raw_print = re.sub(
                r'(?<!\d)(\d{1,3}(?:,\d{3})+)(?!\d)',
                lambda match: match.group(1).replace(',', ''),
                raw_print,
            )
            print_number = parse_print(re.sub(r'[.,:;/·•∙\-\s]+', '.', raw_print))
            if print_number is None:
                match = re.search(r'\d[\d,.]*', raw_print)
                print_number = int(re.sub(r'[,.]', '', match.group())) if match else None
            name = _clean_name(raw_name)
            if name and print_number:
                cards.append({
                    'index': index,
                    'name': name,
                    'series': _clean_name(raw_series) or None,
                    'print': print_number,
                    'wishes': None,
                })
        return cards
    finally:
        image.close()


async def parse_image(url, count, deadline=None):
    deadline = deadline or time.monotonic() + 50
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError('Karuta OCR deadline exceeded')
    timeout = aiohttp.ClientTimeout(total=remaining)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(url) as response:
            response.raise_for_status()
            image_bytes = await response.read()
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError('Karuta OCR deadline exceeded')
    return await asyncio.wait_for(
        asyncio.to_thread(_parse, image_bytes, count, deadline),
        timeout=remaining,
    )
