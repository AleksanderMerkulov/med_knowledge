from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from core.models import PipelineRun, ProcessingLog, RecommendationRun, RecommendationLog

class Command(BaseCommand):
    help='Отметить прерванные RUNNING-задачи ошибкой. Сначала остановите все worker-процессы.'
    def add_arguments(self, parser):
        parser.add_argument('--confirm-worker-stopped',action='store_true')
    @transaction.atomic
    def handle(self,*args,**opts):
        if not opts['confirm_worker_stopped']:
            raise CommandError('Остановите worker и передайте --confirm-worker-stopped.')
        for job in PipelineRun.objects.filter(status='RUNNING'):
            job.status='FAILED'; job.error='Worker был прерван; запустите новую обработку.'; job.finished_at=timezone.now()
            job.save(update_fields=['status','error','finished_at'])
            ProcessingLog.objects.create(pipeline=job,level='ERROR',message=job.error)
        for job in RecommendationRun.objects.filter(status='RUNNING'):
            job.status='FAILED'; job.error='Worker был прерван; создайте новый запуск КР.'; job.finished_at=timezone.now(); job.save(update_fields=['status','error','finished_at'])
            RecommendationLog.objects.create(run=job,level='ERROR',message=job.error)
        self.stdout.write('Готово. История сохранена.')
