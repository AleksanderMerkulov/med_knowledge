import json, os, time
from django.conf import settings
from core.models import ProcessingLog
from .llm import make_client
from .knowledge import extract_theses, build_graph, normalize_graph, schema_validator

def default_schema():
    return json.loads((settings.BASE_DIR/'schemas'/'kr_flat.schema.json').read_text(encoding='utf-8'))

def get_schema(target):
    schema=target.project.ontology.schema if target.project.ontology_id else default_schema()
    schema_validator(schema)
    return schema

class Cancelled(RuntimeError): cancelled=True

def run_knowledge(job,stage,payload):
    schema=get_schema(job.target)
    client=make_client()
    def ask(operation,instructions,data):
        job.refresh_from_db(fields=['cancel_requested'])
        if job.cancel_requested: raise Cancelled('Cancellation requested')
        encoded=json.dumps(data,ensure_ascii=False)
        # UTF-8 bytes are a conservative proxy for token count for common BPEs, not an exact tokenizer.
        limit=int(os.getenv('LLM_MAX_INPUT_TOKENS','100000'))
        if len((encoded+instructions).encode('utf-8'))>limit:
            raise ValueError('Input exceeds conservative request budget; no truncation performed.')
        started=time.monotonic()
        log=ProcessingLog.objects.create(pipeline=job,stage=stage,message=f'LLM {operation}: request',details={'operation':operation,'model':client.model,'system_prompt':instructions,'user_content':data})
        try:
            r=client.complete_json(system_prompt=instructions,user_content=data,max_output_tokens=int(os.getenv('LLM_MAX_OUTPUT_TOKENS','16384')))
            log.details.update({'response':r.response.text,'request_id':r.response.request_id,'model_actual':r.response.model,'prompt_tokens':r.response.prompt_tokens,'completion_tokens':r.response.completion_tokens,'elapsed_seconds':time.monotonic()-started})
            log.message=f'LLM {operation}: response'; log.save(update_fields=['details','message'])
            if not isinstance(r.data,dict): raise ValueError('Expected JSON object')
            return r.data
        except Exception as exc:
            log.level='ERROR'; log.details.update({'error':str(exc),'elapsed_seconds':time.monotonic()-started}); log.save(update_fields=['details','level']); raise
    try:
        from .typed_knowledge import is_typed, extract
        if stage==2 and is_typed(schema):return extract(payload,schema,ask)
        return {2:extract_theses,3:build_graph,4:normalize_graph}[stage](payload,schema,ask)
    finally: client.close()
