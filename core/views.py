import copy, hashlib, json
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Prefetch
from django.http import HttpResponse, JsonResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import content_disposition_header
from django.views.decorators.http import require_POST, require_safe, require_http_methods
from core.models import Document, OntologyVersion, Project, ProjectDocument, PipelineRun, StageHead, StageResult
from services.library import inspect_pdf
from services.versions import save_version

@require_safe
def home(request):
    return render(request,'core/home.html',{'projects':Project.objects.all().order_by('-pk'),'ontologies':OntologyVersion.objects.all()})

@require_http_methods(['GET','POST'])
def library(request):
    reports=[]
    if request.method=='POST':
        for f in request.FILES.getlist('documents'):
            try:
                if f.size>settings.MAX_PDF_BYTES: raise ValueError('Превышен лимит файла.')
                content=f.read(settings.MAX_PDF_BYTES+1)
                attrs=inspect_pdf(content,f.name,settings.MAX_PDF_BYTES)
                sha=attrs.pop('sha256')
                doc,created=Document.objects.get_or_create(sha256=sha,defaults={**attrs,'content':content})
                reports.append((f.name, 'Загружен' if created else 'Уже в библиотеке',True))
            except Exception as exc: reports.append((f.name,str(exc),False))
    docs=Document.objects.defer('content').order_by('-pk')
    if q:=request.GET.get('q','').strip(): docs=docs.filter(filename__icontains=q)
    return render(request,'core/library.html',{'documents':docs,'reports':reports})

@require_safe
def pdf(request,pk):
    d=get_object_or_404(Document,pk=pk)
    response=HttpResponse(bytes(d.content),content_type='application/pdf')
    response['Content-Disposition']=content_disposition_header(request.GET.get('download')=='1',d.filename)
    response['X-Content-Type-Options']='nosniff'
    response['Cache-Control']='no-store'
    return response

@require_http_methods(['GET','POST'])
def metadata(request,pk):
    d=get_object_or_404(Document.objects.defer('content'),pk=pk); error=None
    if request.method=='POST':
        try:
            data=json.loads(request.POST.get('metadata',''))
            if not isinstance(data,dict): raise ValueError('Требуется JSON-объект.')
            d.metadata=data; d.save(update_fields=['metadata']); return redirect('library')
        except ValueError as exc: error=str(exc)
    return render(request,'core/metadata.html',{'document':d,'data':json.dumps(d.metadata,ensure_ascii=False,indent=2),'error':error})

@require_http_methods(['GET','POST'])
def ontologies(request):
    error=None
    if request.method=='POST':
        try:
            f=request.FILES['schema']; raw=f.read(2*1024*1024+1)
            if len(raw)>2*1024*1024: raise ValueError('Схема превышает 2 МБ.')
            data=json.loads(raw)
            if not isinstance(data,dict): raise ValueError('Требуется JSON-объект.')
            from services.knowledge import schema_validator
            try: schema_validator(data)
            except Exception as exc: raise ValueError(str(exc)) from exc
            canonical=json.dumps(data,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()
            OntologyVersion.objects.get_or_create(sha256=hashlib.sha256(canonical).hexdigest(),defaults={'name':f.name[:255],'schema':data})
            return redirect('ontologies')
        except (KeyError,ValueError) as exc: error=str(exc)
    return render(request,'core/ontologies.html',{'ontologies':OntologyVersion.objects.all(),'error':error})

@require_POST
def create_project(request):
    title=request.POST.get('title','').strip()
    age=request.POST.get('age_category','mixed')
    if not title or len(title)>255 or age not in ('adults','children','mixed'): return HttpResponseBadRequest('Некорректные данные проекта.')
    oid=request.POST.get('ontology')
    if oid: ont=get_object_or_404(OntologyVersion,pk=oid)
    else:
        from services.typed_knowledge import typed_schema
        data=typed_schema(); canonical=json.dumps(data,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()
        ont,_=OntologyVersion.objects.get_or_create(sha256=hashlib.sha256(canonical).hexdigest(),defaults={'name':'kr_knowledge_v09.schema.json','schema':data})
    p=Project.objects.create(title=title,age_category=age,icd_codes=[c.strip() for c in request.POST.get('icd_codes','').split(',') if c.strip()],developer_org=request.POST.get('developer_org','')[:255],ontology=ont)
    return redirect('project',pk=p.pk)

def render_project(request,p,error=None):
    targets=ProjectDocument.objects.filter(project=p).select_related('document').defer('document__content').prefetch_related('heads',Prefetch('runs',queryset=PipelineRun.objects.order_by('-pk'),to_attr='ordered_runs'))
    available=Document.objects.exclude(pk__in=p.documents.values('pk')).defer('content')
    from services.typed_knowledge import is_typed
    return render(request,'core/project.html',{'typed':bool(p.ontology_id and is_typed(p.ontology.schema)), 'project':p,'targets':targets,'available':available,'queue_error':error})

@require_safe
def project(request,pk):
    return render_project(request,get_object_or_404(Project,pk=pk))

@require_POST
@transaction.atomic
def upgrade_ontology(request,pk):
    p=get_object_or_404(Project,pk=pk)
    if PipelineRun.objects.filter(target__project=p,status__in=['QUEUED','RUNNING']).exists() or p.recommendation_runs.filter(status__in=['QUEUED','RUNNING']).exists():
        return render_project(request,p,'Дождитесь окончания всех задач проекта.')
    from services.typed_knowledge import typed_schema
    data=typed_schema()
    canonical=json.dumps(data,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()
    ont,_=OntologyVersion.objects.get_or_create(sha256=hashlib.sha256(canonical).hexdigest(),defaults={'name':'kr_knowledge_v09.schema.json','schema':data})
    if p.ontology_id!=ont.pk:
        p.ontology=ont;p.save(update_fields=['ontology'])
        StageHead.objects.filter(target__project=p,stage__gte=2).update(stale=True)
    return redirect('project',pk=pk)

@require_POST
def add_documents(request,pk):
    p=get_object_or_404(Project,pk=pk)
    for d in Document.objects.filter(pk__in=request.POST.getlist('documents')).defer('content'):
        ProjectDocument.objects.get_or_create(project=p,document=d)
    return redirect('project',pk=pk)

STAGE_NAMES = {1:'Извлечение текста и чанкинг',2:'Извлечение тезисов',3:'Построение графов',4:'Нормализация графа'}


def enqueue(t,start=1,end=1):
    if not 1<=start<=end<=4: raise ValueError('Допустимые стадии 1–4.')
    if start>1 and not t.heads.filter(stage=start-1,stale=False).exists(): raise ValueError('Нет актуальной предыдущей стадии.')
    try:
        with transaction.atomic(): return PipelineRun.objects.create(target=t,start_stage=start,end_stage=end)
    except IntegrityError:
        active=t.runs.filter(status__in=['QUEUED','RUNNING']).first()
        if active: return active
        raise


def error_page(request,t,message,status=400,result=None):
    return render(request,'core/action_error.html',{'target':t,'error':str(message),'result':result},status=status)

@require_POST
def queue_project(request,pk):
    p=get_object_or_404(Project,pk=pk)
    try:
        start=int(request.POST.get('start_stage',1)); end=int(request.POST.get('end_stage',1))
        if not 1<=start<=end<=4: raise ValueError('Начальная стадия должна быть не больше конечной; допустимы 1–4.')
        targets=list(ProjectDocument.objects.filter(project=p,pk__in=request.POST.getlist('targets')))
        if not targets: return render_project(request,p,'Отметьте хотя бы один документ в списке слева.')
        for t in targets:
            if start>1 and not t.heads.filter(stage=start-1,stale=False).exists():
                raise ValueError(f'Нет актуальной предыдущей стадии: {t.document.filename}')
        with transaction.atomic(): runs=[enqueue(t,start,end) for t in targets]
    except (ValueError,TypeError) as exc: return render_project(request,p,str(exc))
    if len(runs)==1: return redirect('run',pk=runs[0].pk)
    return redirect('project',pk=pk)

@require_POST
def queue_target(request,pk):
    t=get_object_or_404(ProjectDocument,pk=pk)
    try: r=enqueue(t,int(request.POST.get('start_stage',1)),int(request.POST.get('end_stage',1)))
    except (ValueError,TypeError) as exc: return error_page(request,t,exc)
    return redirect('run',pk=r.pk)

@require_safe
def target(request,pk):
    t=get_object_or_404(ProjectDocument.objects.select_related('project','document').defer('document__content'),pk=pk)
    heads={h.stage:h for h in t.heads.select_related('result').defer('result__payload')}
    active_run=t.runs.filter(status__in=['QUEUED','RUNNING']).first()
    stages=[{'number':n,'name':name,'head':heads.get(n),'can_run':not active_run and (n==1 or (n-1 in heads and not heads[n-1].stale)),
             'can_continue':not active_run and n<4 and n in heads and not heads[n].stale,'next_stage':n+1} for n,name in STAGE_NAMES.items()]
    return render(request,'core/target.html',{'target':t,'stages':stages,'active_run':active_run,'versions':t.results.defer('payload').order_by('-stage','-version'),'runs':t.runs.order_by('-pk')})


def result_context(r):
    from services.manual_edit import REVIEW_STATUSES
    from services.semantic_graph import semantic_views
    from services.editor_v04 import field_specs
    from services.knowledge_runner import default_schema
    schema=r.ontology.schema if r.ontology_id else default_schema()
    head=StageHead.objects.filter(target=r.target,stage=r.stage).first()
    active_run=r.target.runs.filter(status__in=['QUEUED','RUNNING']).first()
    is_head=bool(head and head.result_id==r.pk)
    previous_ok=r.stage==1 or StageHead.objects.filter(target=r.target,stage=r.stage-1,result_id=r.input_result_id,stale=False).exists()
    cards=[]
    for c in r.payload.get('cards',[]):
        cards.append({**c,'knowledge_json':json.dumps(c.get('knowledge'),ensure_ascii=False,indent=2),
                      'partial_json':json.dumps(c.get('partial_knowledge') or {},ensure_ascii=False,indent=2),
                      'fragments_json':json.dumps(c.get('fragments',[]),ensure_ascii=False,indent=2),
                      'field_rows':field_specs(c,schema)[1], 'field_mode':field_specs(c,schema)[0]})
    return {'result':r,'stage_name':STAGE_NAMES.get(r.stage),'chunks':r.payload.get('chunks',[]),'head':head,
            'is_head':is_head,'can_edit':is_head and not head.stale and previous_ok and not active_run,
            'can_activate':not active_run and previous_ok and (not is_head or head.stale),
            'can_rerun':not active_run and (r.stage==1 or r.target.heads.filter(stage=r.stage-1,stale=False).exists()),
            'active_run':active_run,'next_stage':r.stage+1,'cards':cards,'graphs':semantic_views(r.payload,r.stage), 'local_cytoscape':(settings.BASE_DIR/'core'/'static'/'core'/'vendor'/'cytoscape.min.js').is_file(), 'versions':r.target.results.filter(stage=r.stage).exclude(pk=r.pk).defer('payload').order_by('-version'),
            'review_statuses':REVIEW_STATUSES,'card_types':('source_recommendation','study_result','description'),
            'report':json.dumps(r.payload.get('report',{}),ensure_ascii=False,indent=2),
            'payload_json':json.dumps(r.payload,ensure_ascii=False,indent=2)}

@require_safe
def result(request,pk):
    r=get_object_or_404(StageResult,pk=pk)
    return render(request,'core/result.html',result_context(r))


def source_version(r):
    while r.stage>1:
        if not r.input_result_id: raise ValueError('Нет сохранённой связи с исходными чанками.')
        r=r.input_result
    return r.payload


@require_POST
def edit_chunks(request,pk):
    r=get_object_or_404(StageResult,pk=pk)
    try:
        if not result_context(r)['can_edit']: raise ValueError('Редактировать можно только актуальную версию при остановленной обработке.')
        action=request.POST.get('action','save')
        if action not in ('save','continue') or (action=='continue' and r.stage>=4): raise ValueError('Недопустимое действие.')
        if r.stage==1:
            payload=copy.deepcopy(r.payload); changed=False
            for c in payload['chunks']:
                key='chunk_'+c['chunk_id']
                if key not in request.POST: continue
                original=c['chunk']; new=request.POST[key]
                excluded=request.POST.get('exclude_'+c['chunk_id'])=='on'
                if not new.strip() and not excluded: raise ValueError('Пустой чанк нужно исключить из обработки.')
                if original!=new:
                    c.setdefault('metadata',{})['manual_edit']=True
                    c['chunk']=new; c['char_count']=len(new); c['token_count_estimate']=None; changed=True
                if bool(c.get('metadata',{}).get('excluded'))!=excluded:
                    c.setdefault('metadata',{})['excluded']=excluded; changed=True
        elif r.stage in (2,3,4):
            from services.manual_edit import edit_card
            from services.knowledge_runner import default_schema
            schema=r.ontology.schema if r.ontology_id else default_schema()
            changes={k:request.POST[k] for k in ('statement','quote','statement_type','review_status')}
            if request.POST.get('editor')=='fields':
                from services.editor_v04 import parse_fields
                card=next((c for c in r.payload['cards'] if c['id']==request.POST['card_id']),None)
                if card is None: raise ValueError('Карточка не найдена.')
                knowledge,partial=parse_fields(card,schema,request.POST)
            else:
                knowledge,partial=json.loads(request.POST['knowledge']),json.loads(request.POST['partial_knowledge'])
            changes.update(knowledge=knowledge,partial_knowledge=partial)
            if 'fragments' in request.POST:changes['fragments']=json.loads(request.POST['fragments'])
            payload,changed=edit_card(r.payload,r.stage,request.POST['card_id'],changes,schema,source_version(r),request.POST.get('expert_confirm')=='on')
        else: raise ValueError('Стадия не поддерживается.')
        with transaction.atomic():
            new=r
            if changed:
                status='PARTIAL' if r.stage in (3,4) else r.status
                new,_=save_version(r.target,r.stage,payload,'manual',status,expected_head=r.pk)
            elif not StageHead.objects.filter(target=r.target,stage=r.stage,result=r,stale=False).exists():
                raise ValueError('Версия изменилась. Откройте актуальный результат.')
            if action=='continue':
                if r.target.runs.filter(status__in=['QUEUED','RUNNING']).exists(): raise ValueError('Обработка уже запущена.')
                job=enqueue(r.target,r.stage+1,4)
                return redirect('run',pk=job.pk)
        return redirect('result',pk=new.pk)
    except (ValueError,TypeError,KeyError,IntegrityError) as exc:
        return error_page(request,r.target,exc,result=r)
    except Exception as exc:
        from jsonschema.exceptions import ValidationError
        if isinstance(exc,ValidationError): return error_page(request,r.target,exc.message,result=r)
        raise

@require_POST
@transaction.atomic
def activate(request,pk):
    r=get_object_or_404(StageResult,pk=pk)
    if r.target.runs.filter(status__in=['QUEUED','RUNNING']).exists(): return error_page(request,r.target,'Обработка ещё выполняется.',result=r)
    if r.stage>1 and not StageHead.objects.filter(target=r.target,stage=r.stage-1,result_id=r.input_result_id,stale=False).exists(): return error_page(request,r.target,'Предыдущая версия результата больше не актуальна. Сначала активируйте соответствующую цепочку.',result=r)
    if r.stage>=2 and r.ontology_id!=r.target.project.ontology_id:return error_page(request,r.target,'Версия создана с другой онтологией. Пересчитайте начиная со стадии 2.',result=r)
    old=StageHead.objects.filter(target=r.target,stage=r.stage).first()
    if not old or old.result_id!=r.pk or old.stale:
        StageHead.objects.update_or_create(target=r.target,stage=r.stage,defaults={'result':r,'stale':False})
        StageHead.objects.filter(target=r.target,stage__gt=r.stage).update(stale=True)
    if request.POST.get('action')=='continue' and r.stage<4:
        job=enqueue(r.target,r.stage+1,4)
        return redirect('run',pk=job.pk)
    return redirect('result',pk=r.pk)

@require_safe
def result_json(request,pk):
    r=get_object_or_404(StageResult,pk=pk)
    response=JsonResponse(r.payload,json_dumps_params={'ensure_ascii':False,'indent':2})
    response['Content-Disposition']=f'attachment; filename="stage-{r.stage}-v{r.version}.json"'
    return response

@require_safe
def run(request,pk):
    r=get_object_or_404(PipelineRun,pk=pk)
    return render(request,'core/run.html',{'run':r,'logs':r.logs.order_by('pk'),'results':StageResult.objects.filter(pipeline=r).defer('payload').order_by('stage','version')})

@require_POST
def cancel(request,pk):
    r=get_object_or_404(PipelineRun,pk=pk)
    if not PipelineRun.objects.filter(pk=pk,status='QUEUED').update(status='CANCELLED',finished_at=timezone.now()):
        PipelineRun.objects.filter(pk=pk,status='RUNNING').update(cancel_requested=True)
    return redirect('run',pk=pk)

@require_POST
def transform_chunk(request,pk):
    r=get_object_or_404(StageResult,pk=pk,stage=1)
    try:
        if not result_context(r)['can_edit']: raise ValueError('Откройте актуальную версию без активной обработки.')
        from services.editor_v04 import chunk_transform
        ids=request.POST.getlist('chunk_ids'); op=request.POST['operation']
        payload=chunk_transform(r.payload,op,ids,int(request.POST['split_at']) if op=='split' else None,request.POST.get('edited_text') if op=='split' else None)
        new,_=save_version(r.target,1,payload,'manual',r.status,expected_head=r.pk)
        return redirect('result',pk=new.pk)
    except (ValueError,TypeError,KeyError,IntegrityError) as exc: return error_page(request,r.target,exc,result=r)

@require_POST
def normalization_decision(request,pk):
    r=get_object_or_404(StageResult,pk=pk,stage=4)
    try:
        if not result_context(r)['can_edit']: raise ValueError('Откройте актуальную версию без активной обработки.')
        from services.editor_v04 import decide_normalization
        payload=decide_normalization(r.payload,request.POST['kind'],int(request.POST['index']),request.POST['decision'],request.POST.get('reason',''))
        new,_=save_version(r.target,4,payload,'manual',r.status,expected_head=r.pk)
        return redirect('result',pk=new.pk)
    except (ValueError,TypeError,KeyError,IntegrityError) as exc: return error_page(request,r.target,exc,result=r)

@require_safe
def compare_versions(request,pk):
    import difflib
    r=get_object_or_404(StageResult,pk=pk)
    other=get_object_or_404(StageResult,pk=request.GET.get('other','0'),target=r.target,stage=r.stage)
    def records(x):
        if x.stage==1: return {c['chunk_id']:c for c in x.payload.get('chunks',[])}
        return {c['id']:c for c in x.payload.get('cards',[])}
    a,b=records(other),records(r); added=sorted(set(b)-set(a)); removed=sorted(set(a)-set(b)); modified=sorted(k for k in set(a)&set(b) if a[k]!=b[k])
    def pretty(o): return json.dumps(o,ensure_ascii=False,indent=2,sort_keys=True).splitlines()
    diff='\n'.join(difflib.unified_diff(pretty(other.payload),pretty(r.payload),fromfile=f'v{other.version}',tofile=f'v{r.version}',lineterm=''))
    return render(request,'core/compare.html',{'result':r,'other':other,'added':added,'removed':removed,'modified':modified,'diff':diff})
