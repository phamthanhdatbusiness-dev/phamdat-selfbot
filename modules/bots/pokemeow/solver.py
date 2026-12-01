import asyncio
import io
from pathlib import Path


MODEL_PATH = Path('assets/pokemeow/solver')
_model = None


def _predict(image_data):
    global _model
    import numpy as np
    import tensorflow as tf
    from PIL import Image

    if _model is None:
        _model = tf.saved_model.load(str(MODEL_PATH))
    image = np.array(Image.open(io.BytesIO(image_data)).convert('RGB')).astype(np.uint8)
    output = _model(tf.convert_to_tensor(image)[tf.newaxis, ...])
    count = int(output['num_detections'])
    classes = output['detection_classes'][0, :count].numpy().astype(int)
    boxes = output['detection_boxes'][0, :count].numpy()
    scores = output['detection_scores'][0, :count].numpy()
    values = []
    for label, box, score in zip(classes, boxes, scores):
        if score >= 0.82 and 1 <= label <= 20:
            value = str((label - 1) % 10)
            values.append((box[1], value))
    return ''.join(value for _, value in sorted(values))


async def solve(image_data):
    """Run the supplied local SavedModel, if its optional runtime is installed."""
    if not MODEL_PATH.is_dir() or not (MODEL_PATH / 'saved_model.pb').is_file() or not image_data:
        return ''
    try:
        return await asyncio.to_thread(_predict, image_data)
    except (ImportError, OSError, ValueError):
        return ''
