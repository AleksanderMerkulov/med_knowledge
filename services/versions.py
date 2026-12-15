from django.db import transaction
from django.db.models import Max
from core.models import StageResult, StageHead, PipelineRun

@transaction.atomic
def save_version(target, stage, payload, origin, status, pipeline=None, expected_head=None):
    head=StageHead.objects.filter(target=target,stage=stage).select_related('result').first()
    current=head.result if head else None
    if origin=='manual':
        if head is None or head.stale or current is None or current.pk != expected_head: raise ValueError('Версия изменилась. Откройте актуальный результат.')
        if PipelineRun.objects.filter(target=target,status__in=['QUEUED','RUNNING']).exists(): raise ValueError('Дождитесь окончания обработки.')
    next_version=(StageResult.objects.filter(target=target,stage=stage).aggregate(n=Max('version'))['n'] or 0)+1
    upstream=StageHead.objects.filter(target=target,stage=stage-1,stale=False).first()
    if stage in (3,4):
        from .semantic_graph import attach_semantic
        payload=attach_semantic(payload,stage)
    r=StageResult.objects.create(target=target,stage=stage,version=next_version,payload=payload,origin=origin,status=status,pipeline=pipeline,parent=current,input_result=upstream.result if upstream else None,ontology=target.project.ontology)
    # Never silently replace a manually edited active result with an automated one.
    if origin=='auto' and current and current.origin=='manual': return r,False
    StageHead.objects.update_or_create(target=target,stage=stage,defaults={'result':r,'stale':False})
    StageHead.objects.filter(target=target,stage__gt=stage).update(stale=True)
    return r,True
