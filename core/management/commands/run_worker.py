import time
from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone
from core.models import PipelineRun, ProcessingLog, StageHead, RecommendationRun
from services.extraction import extract
from services.versions import save_version

class Command(BaseCommand):
    help='Обработчик очереди. Запускайте один экземпляр.'
    def add_arguments(self, parser): parser.add_argument('--once',action='store_true')
    def handle(self,*args,**opts):
        self.stdout.write(self.style.SUCCESS("Worker started. Waiting for tasks..."))
        while True:
            job=PipelineRun.objects.filter(status='QUEUED').order_by('pk').first()
            if not job:
                kr=RecommendationRun.objects.filter(status='QUEUED').order_by('pk').first()
                if kr:
                    from services.kr_runner import run_recommendation
                    self.stdout.write(f'KR #{kr.pk}: started')
                    run_recommendation(kr)
                    kr.refresh_from_db(); self.stdout.write(f'KR #{kr.pk}: {kr.status}')
                    if opts['once']: return
                    continue
                if opts['once']: return
                time.sleep(2); continue
            if not PipelineRun.objects.filter(pk=job.pk,status='QUEUED').update(status='RUNNING',started_at=timezone.now()): continue
            self.stdout.write(f"Run #{job.pk}: stages {job.start_stage}-{job.end_stage}")
            stage=job.start_stage
            try:
                if not 1<=job.start_stage<=job.end_stage<=4: raise ValueError('Допустимые стадии 1–4.')
                partial=False
                for stage in range(job.start_stage,job.end_stage+1):
                    job.refresh_from_db()
                    if job.cancel_requested: job.status='CANCELLED'; break
                    self.stdout.write(f"Run #{job.pk}: stage {stage} started")
                    ProcessingLog.objects.create(pipeline=job,stage=stage,message=f'Начало стадии {stage}')
                    if stage==1:
                        payload,status=extract(bytes(job.target.document.content),settings.MEDIA_ROOT/'extraction'/str(job.pk),job.target.document.filename)
                    else:
                        from services.knowledge_runner import run_knowledge
                        head=StageHead.objects.filter(target=job.target,stage=stage-1,stale=False).select_related('result').first()
                        if not head: raise ValueError('Нет актуального результата предыдущей стадии.')
                        payload,status=run_knowledge(job,stage,head.result.payload)
                    job.refresh_from_db()
                    if job.cancel_requested: job.status='CANCELLED'; break
                    result,active=save_version(job.target,stage,payload,'auto',status,pipeline=job)
                    ProcessingLog.objects.create(pipeline=job,stage=stage,message=f'Создана версия {result.version}',details={'activated':active,'status':status})
                    self.stdout.write(f"Run #{job.pk}: stage {stage} -> {status}, version {result.version}")
                    partial|=status=='PARTIAL'
                    if not active:
                        job.status='PARTIAL'; job.error='Новая версия сохранена, но ручная версия защищена. Выберите актуальную версию и продолжите со следующей стадии.'; break
                    job.status='PARTIAL' if partial else status
            except Exception as exc:
                job.refresh_from_db(fields=['cancel_requested'])
                job.status='CANCELLED' if job.cancel_requested else 'FAILED'; job.error=f'{type(exc).__name__}: {exc}'
                ProcessingLog.objects.create(pipeline=job,stage=stage,level='ERROR',message=job.error)
            job.finished_at=timezone.now(); job.save(update_fields=['status','error','finished_at'])
            self.stdout.write(f"Run #{job.pk}: {job.status}")
            if job.error: self.stderr.write(job.error)
            if opts['once']: return
