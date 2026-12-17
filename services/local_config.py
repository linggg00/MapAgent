"""Optional machine-local settings; environment variables take precedence."""
import json
import os
import logging
from pathlib import Path


def load_local_settings() -> None:
    path = Path(__file__).resolve().parents[1] / 'runtime' / 'local_settings.json'
    if not path.exists():
        return
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            raise ValueError()
    except (ValueError, OSError):
        logging.getLogger(__name__).warning('本地配置文件格式无效，请核对 runtime/local_settings.json；将继续使用环境变量。')
        return
    allowed = {'AMAP_API_KEY', 'AMAP_JS_API_KEY', 'AMAP_SECURITY_JS_CODE',
               'MAP_AGENT_LLM_BASE_URL', 'MAP_AGENT_LLM_MODEL', 'MAP_AGENT_LLM_API_KEY',
               'MAP_AGENT_LLM_TIMEOUT'}
    for key, value in data.items():
        if key in allowed and isinstance(value, (str, int, float)):
            os.environ.setdefault(key, str(value))
