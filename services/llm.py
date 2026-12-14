import json, os
from .llm_client_v2 import LLMClient

def make_client():
    return LLMClient(timeout=float(os.getenv('LLM_TIMEOUT','300')),
                     max_retries=int(os.getenv('LLM_MAX_RETRIES','2')),
                     supports_json_mode=os.getenv('LLM_SUPPORTS_JSON_MODE','true').lower()=='true',
                     default_extra_body=json.loads(os.getenv('LLM_EXTRA_BODY_JSON','{}')))
