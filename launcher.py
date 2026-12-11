import os
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn


def azure_mapping():
    if os.getenv('CLAUSEWORK_AZURE_MAPPING') != '1':
        return
    key = os.getenv('AZURE_OPENAI_API_KEY', '').strip()
    if not key:
        raise SystemExit('Azure mapping requires AZURE_OPENAI_API_KEY.')
    base = 'https://aipulseevalleaderboard.openai.azure.com/openai/v1'
    os.environ.update(CLAUSEWORK_LIVE_LLM='1', CLAUSEWORK_LLM_URL=base + '/chat/completions',
                      CLAUSEWORK_LLM_MODEL='gpt-5.6-sol', CLAUSEWORK_LLM_API_KEY=key,
                      AZURE_OPENAI_BASE_URL=base, AZURE_OPENAI_CHAT_DEPLOYMENT='gpt-5.6-sol')
    os.environ.setdefault('CLAUSEWORK_LIVE_EVAL', '1')


def local_tracing():
    config = os.getenv('CLAUSEWORK_LANGWATCH_CONFIG')
    if not config:
        return
    allowed = {'LANGWATCH_ENDPOINT', 'LANGWATCH_API_KEY', 'LANGWATCH_PROJECT_ID'}
    values = {}
    for line in Path(config).read_text().splitlines():
        key, _, value = line.partition('=')
        if key.strip() in allowed:
            values[key.strip()] = value.strip().strip('\"\'')
    endpoint = os.environ.get('LANGWATCH_ENDPOINT', values.get('LANGWATCH_ENDPOINT', ''))
    if urlsplit(endpoint).hostname not in {'localhost', '127.0.0.1', '::1'}:
        raise SystemExit('Only loopback LangWatch endpoints may reuse a local reference config.')
    for key, value in values.items():
        os.environ.setdefault(key, value)


if __name__ == '__main__':
    azure_mapping()
    local_tracing()
    uvicorn.run('main:app', host='127.0.0.1', port=int(os.getenv('PORT', '8078')), access_log=False)
