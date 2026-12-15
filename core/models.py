from django.db import models

class Document(models.Model):
    sha256 = models.CharField(max_length=64, unique=True)
    filename = models.CharField(max_length=255)
    content = models.BinaryField(editable=False)
    size = models.PositiveBigIntegerField()
    page_count = models.PositiveIntegerField()
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    def __str__(self): return self.filename

class OntologyVersion(models.Model):
    name = models.CharField(max_length=255)
    sha256 = models.CharField(max_length=64, unique=True)
    schema = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

class Project(models.Model):
    title = models.CharField(max_length=255)
    age_category = models.CharField(max_length=10, choices=[('adults','Взрослые'),('children','Дети'),('mixed','Все')], default='mixed')
    icd_codes = models.JSONField(default=list, blank=True)
    developer_org = models.CharField(max_length=255, blank=True)
    ontology = models.ForeignKey(OntologyVersion, null=True, blank=True, on_delete=models.PROTECT)
    documents = models.ManyToManyField(Document, through='ProjectDocument')
    created_at = models.DateTimeField(auto_now_add=True)
    def __str__(self): return self.title

class ProjectDocument(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE)
    document = models.ForeignKey(Document, on_delete=models.PROTECT)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['project','document'], name='unique_project_document')]

class PipelineRun(models.Model):
    target = models.ForeignKey(ProjectDocument, on_delete=models.PROTECT, related_name='runs')
    start_stage = models.PositiveSmallIntegerField(default=1)
    end_stage = models.PositiveSmallIntegerField(default=1)
    status = models.CharField(max_length=20, default='QUEUED')
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)
    cancel_requested = models.BooleanField(default=False)
    error = models.TextField(blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['target'],condition=models.Q(status__in=['QUEUED','RUNNING']),name='one_active_run_per_target')]

class StageResult(models.Model):
    target = models.ForeignKey(ProjectDocument, on_delete=models.PROTECT, related_name='results')
    stage = models.PositiveSmallIntegerField()
    version = models.PositiveIntegerField()
    pipeline = models.ForeignKey(PipelineRun, null=True, on_delete=models.PROTECT)
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT)
    input_result = models.ForeignKey('self', null=True, blank=True, related_name='dependent_results', on_delete=models.PROTECT)
    ontology = models.ForeignKey(OntologyVersion, null=True, on_delete=models.PROTECT)
    origin = models.CharField(max_length=10, choices=[('auto','Автоматически'),('manual','Вручную')])
    status = models.CharField(max_length=20, default='COMPLETED')
    payload = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['target','stage','version'],name='unique_stage_version')]

class StageHead(models.Model):
    target = models.ForeignKey(ProjectDocument, on_delete=models.PROTECT, related_name='heads')
    stage = models.PositiveSmallIntegerField()
    result = models.ForeignKey(StageResult, on_delete=models.PROTECT)
    stale = models.BooleanField(default=False)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['target','stage'],name='unique_stage_head')]

class ProcessingLog(models.Model):
    pipeline = models.ForeignKey(PipelineRun, on_delete=models.PROTECT, related_name='logs')
    stage = models.PositiveSmallIntegerField(null=True)
    level = models.CharField(max_length=10, default='INFO')
    message = models.TextField()
    details = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

class RecommendationRun(models.Model):
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name='recommendation_runs')
    status = models.CharField(max_length=20, default='QUEUED')
    configuration = models.JSONField(default=dict)
    payload = models.JSONField(default=dict)
    progress = models.CharField(max_length=255, blank=True)
    error = models.TextField(blank=True)
    cancel_requested = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['project'],condition=models.Q(status__in=['QUEUED','RUNNING']),name='one_active_kr_run_per_project')]

class RecommendationInput(models.Model):
    run = models.ForeignKey(RecommendationRun,on_delete=models.CASCADE,related_name='inputs')
    result = models.ForeignKey(StageResult,on_delete=models.PROTECT)
    metadata = models.JSONField(default=dict)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['run','result'],name='unique_kr_input')]

class RecommendationLog(models.Model):
    run = models.ForeignKey(RecommendationRun,on_delete=models.CASCADE,related_name='logs')
    level = models.CharField(max_length=10,default='INFO')
    message = models.TextField()
    details = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
