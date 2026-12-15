from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    dependencies=[('core','0001_initial')]
    operations=[
        migrations.CreateModel(name='RecommendationRun',fields=[
            ('id',models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name='ID')),
            ('status',models.CharField(default='QUEUED',max_length=20)),('configuration',models.JSONField(default=dict)),('payload',models.JSONField(default=dict)),('progress',models.CharField(blank=True,max_length=255)),('error',models.TextField(blank=True)),('cancel_requested',models.BooleanField(default=False)),('created_at',models.DateTimeField(auto_now_add=True)),('started_at',models.DateTimeField(null=True)),('finished_at',models.DateTimeField(null=True)),('project',models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,related_name='recommendation_runs',to='core.project'))],options={'constraints':[models.UniqueConstraint(condition=models.Q(status__in=['QUEUED','RUNNING']),fields=('project',),name='one_active_kr_run_per_project')]}),
        migrations.CreateModel(name='RecommendationInput',fields=[('id',models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name='ID')),('metadata',models.JSONField(default=dict)),('result',models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,to='core.stageresult')),('run',models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,related_name='inputs',to='core.recommendationrun'))],options={'constraints':[models.UniqueConstraint(fields=('run','result'),name='unique_kr_input')]}),
        migrations.CreateModel(name='RecommendationLog',fields=[('id',models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name='ID')),('level',models.CharField(default='INFO',max_length=10)),('message',models.TextField()),('details',models.JSONField(default=dict)),('created_at',models.DateTimeField(auto_now_add=True)),('run',models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,related_name='logs',to='core.recommendationrun'))])]
