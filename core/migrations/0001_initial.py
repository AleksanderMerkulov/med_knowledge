from django.db import migrations, models
import django.db.models.deletion as deletion

class Migration(migrations.Migration):
    initial = True
    dependencies = []
    operations = [
        migrations.CreateModel(name='Document', fields=[
            ('id',models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name='ID')),
            ('sha256',models.CharField(max_length=64,unique=True)),('filename',models.CharField(max_length=255)),
            ('content',models.BinaryField(editable=False)),('size',models.PositiveBigIntegerField()),('page_count',models.PositiveIntegerField()),
            ('metadata',models.JSONField(blank=True,default=dict)),('created_at',models.DateTimeField(auto_now_add=True))]),
        migrations.CreateModel(name='OntologyVersion', fields=[
            ('id',models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name='ID')),
            ('name',models.CharField(max_length=255)),('sha256',models.CharField(max_length=64,unique=True)),
            ('schema',models.JSONField()),('created_at',models.DateTimeField(auto_now_add=True))]),
        migrations.CreateModel(name='Project', fields=[
            ('id',models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name='ID')),
            ('title',models.CharField(max_length=255)),('age_category',models.CharField(choices=[('adults','Взрослые'),('children','Дети'),('mixed','Все')],default='mixed',max_length=10)),
            ('icd_codes',models.JSONField(blank=True,default=list)),('developer_org',models.CharField(blank=True,max_length=255)),
            ('created_at',models.DateTimeField(auto_now_add=True)),('ontology',models.ForeignKey(blank=True,null=True,on_delete=deletion.PROTECT,to='core.ontologyversion'))]),
        migrations.CreateModel(name='ProjectDocument', fields=[
            ('id',models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name='ID')),
            ('project',models.ForeignKey(on_delete=deletion.CASCADE,to='core.project')),('document',models.ForeignKey(on_delete=deletion.PROTECT,to='core.document'))],options={'constraints':[models.UniqueConstraint(fields=('project','document'),name='unique_project_document')]}),
        migrations.AddField(model_name='project',name='documents',field=models.ManyToManyField(through='core.ProjectDocument',to='core.document')),
        migrations.CreateModel(name='PipelineRun', fields=[
            ('id',models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name='ID')),
            ('start_stage',models.PositiveSmallIntegerField(default=1)),('end_stage',models.PositiveSmallIntegerField(default=1)),
            ('status',models.CharField(default='QUEUED',max_length=20)),('created_at',models.DateTimeField(auto_now_add=True)),
            ('started_at',models.DateTimeField(null=True)),('finished_at',models.DateTimeField(null=True)),
            ('cancel_requested',models.BooleanField(default=False)),('error',models.TextField(blank=True)),
            ('target',models.ForeignKey(on_delete=deletion.PROTECT,related_name='runs',to='core.projectdocument'))],options={'constraints':[models.UniqueConstraint(condition=models.Q(status__in=['QUEUED','RUNNING']),fields=('target',),name='one_active_run_per_target')]}),
        migrations.CreateModel(name='StageResult', fields=[
            ('id',models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name='ID')),
            ('stage',models.PositiveSmallIntegerField()),('version',models.PositiveIntegerField()),('origin',models.CharField(choices=[('auto','Автоматически'),('manual','Вручную')],max_length=10)),
            ('status',models.CharField(default='COMPLETED',max_length=20)),('payload',models.JSONField()),('created_at',models.DateTimeField(auto_now_add=True)),
            ('target',models.ForeignKey(on_delete=deletion.PROTECT,related_name='results',to='core.projectdocument')),
            ('pipeline',models.ForeignKey(null=True,on_delete=deletion.PROTECT,to='core.pipelinerun')),
            ('parent',models.ForeignKey(blank=True,null=True,on_delete=deletion.PROTECT,to='core.stageresult')),
            ('input_result',models.ForeignKey(blank=True,null=True,on_delete=deletion.PROTECT,related_name='dependent_results',to='core.stageresult')),
            ('ontology',models.ForeignKey(null=True,on_delete=deletion.PROTECT,to='core.ontologyversion'))],options={'constraints':[models.UniqueConstraint(fields=('target','stage','version'),name='unique_stage_version')]}),
        migrations.CreateModel(name='StageHead', fields=[
            ('id',models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name='ID')),
            ('stage',models.PositiveSmallIntegerField()),('stale',models.BooleanField(default=False)),
            ('target',models.ForeignKey(on_delete=deletion.PROTECT,related_name='heads',to='core.projectdocument')),
            ('result',models.ForeignKey(on_delete=deletion.PROTECT,to='core.stageresult'))],options={'constraints':[models.UniqueConstraint(fields=('target','stage'),name='unique_stage_head')]}),
        migrations.CreateModel(name='ProcessingLog', fields=[
            ('id',models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name='ID')),
            ('stage',models.PositiveSmallIntegerField(null=True)),('level',models.CharField(default='INFO',max_length=10)),
            ('message',models.TextField()),('details',models.JSONField(blank=True,default=dict)),('created_at',models.DateTimeField(auto_now_add=True)),
            ('pipeline',models.ForeignKey(on_delete=deletion.PROTECT,related_name='logs',to='core.pipelinerun'))]),
    ]
