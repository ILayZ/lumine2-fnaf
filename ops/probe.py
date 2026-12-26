"""Local SASH readiness and one synthetic inference. Never execute actions."""
import io
import json
import sys
from pathlib import Path
from benchmark import request
from base64 import b64encode


def ready():
    health = json.loads(request('/health'))
    return (isinstance(health, dict) and health.get('status') == 'ok'
            and health.get('engine') == 'sash' and health.get('busy') is False)


def smoke():
    from PIL import Image
    image = io.BytesIO()
    Image.new('RGB', (1024, 576), 'gray').save(image, 'JPEG')
    url = 'data:image/jpeg;base64,' + b64encode(image.getvalue()).decode()
    prompt = Path('sash/assets/default_prompt.txt').read_text()
    prompt = prompt.replace('<thinking_mode>', 'Adaptive Thinking').replace('<instruction>', 'Look forward.')
    messages = [
        dict(role='system', content=prompt),
        dict(role='user', content=[dict(type='image_url', image_url=dict(url=url))]),
    ]
    try:
        body = dict(messages=messages, stream=False, max_tokens=512, action_only=False)
        reply = json.loads(request('/v1/chat/completions', body, timeout=600))
        if not (reply['choices'][0]['message']['content'] or '').strip():
            raise ValueError('Empty SASH response')
    finally:
        request('/reset', {}, timeout=5)


if __name__ == '__main__':
    if not ready():
        sys.exit(1)
    if '--smoke' in sys.argv:
        smoke()
