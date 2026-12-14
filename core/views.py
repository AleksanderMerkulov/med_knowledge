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
        from services.knowledge_runner import default_schema
        data=default_schema(); canonical=json.dumps(data,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()
        ont,_=OntologyVersion.objects.get_or_create(sha256=hashlib.sha256(canonical).hexdigest(),defaults={'name':'kr_flat.schema.json','schema':data})
    p=Project.objects.create(title=title,age_category=age,icd_codes=[c.strip() for c in request.POST.get('icd_codes','').split(',') if c.strip()],developer_org=request.POST.get('developer_org','')[:255],ontology=ont)
    return redirect('project',pk=p.pk)

def render_project(request,p,error=None):
    targets=ProjectDocument.objects.filter(project=p).select_related('document').defer('document__content').prefetch_related('heads',Prefetch('runs',queryset=PipelineRun.objects.order_by('-pk'),to_attr='ordered_runs'))
    available=Document.objects.exclude(pk__in=p.documents.values('pk')).defer('content')
    return render(request,'core/project.html',{'project':p,'targets':targets,'available':available,'queue_error':error})

@require_safe
def project(request,pk):
    return render_project(request,get_object_or_404(Project,pk=pk))

@require_POST
def add_documents(request,pk):
    p=get_object_or_404(Project,pk=pk)
    for d in Document.objects.filter(pk__in=request.POST.getlist('documents')).defer('content'):
        ProjectDocument.objects.get_or_create(project=p,document=d)
    return redirect('project',pk=pk)

def enqueue(t,start=1,end=1):
    if not 1<=start<=end<=4: raise ValueError('Допустимые стадии 1–4.')
    if start>1 and not t.heads.filter(stage=start-1,stale=False).exists(): raise ValueError('Нет актуальной предыдущей стадии.')
    try:
        with transaction.atomic(): return PipelineRun.objects.create(target=t,start_stage=start,end_stage=end)
    except IntegrityError:
        return PipelineRun.objects.filter(target=t,status__in=['QUEUED','RUNNING']).first()

@require_POST
def queue_project(request,pk):
    p=get_object_or_404(Project,pk=pk)
    try:
        end=int(request.POST.get('end_stage',1))
        if not 1<=end<=4: raise ValueError('Допустимые стадии 1–4.')
        targets=list(ProjectDocument.objects.filter(project=p,pk__in=request.POST.getlist('targets')))
        if not targets: return render_project(request,p,'Отметьте хотя бы один документ в списке слева.')
        runs=[enqueue(t,1,end) for t in targets]
    except (ValueError,TypeError) as exc: return render_project(request,p,str(exc))
    if len(runs)==1 and runs[0]: return redirect('run',pk=runs[0].pk)
    return redirect('project',pk=pk)

@require_POST
def queue_target(request,pk):
    t=get_object_or_404(ProjectDocument,pk=pk)
    try: r=enqueue(t,int(request.POST.get('start_stage',1)),int(request.POST.get('end_stage',1)))
    except ValueError as exc: return HttpResponseBadRequest(str(exc))
    return redirect('run',pk=r.pk) if r else redirect('target',pk=pk)

@require_safe
def target(request,pk):
    t=get_object_or_404(ProjectDocument.objects.select_related('project','document').defer('document__content'),pk=pk)
    return render(request,'core/target.html',{'target':t,'heads':t.heads.select_related('result').defer('result__payload'),'versions':t.results.defer('payload').order_by('-stage','-version'),'runs':t.runs.order_by('-pk')})

@require_safe
def result(request,pk):
    r=get_object_or_404(StageResult,pk=pk)
    head=StageHead.objects.filter(target=r.target,stage=r.stage).first()
    return render(request,'core/result.html',{'result':r,'chunks':r.payload.get('chunks',[]),'head':head,'report':json.dumps(r.payload.get('report',{}),ensure_ascii=False,indent=2),'payload_json':json.dumps(r.payload,ensure_ascii=False,indent=2)})

@require_POST
def edit_chunks(request,pk):
    r=get_object_or_404(StageResult,pk=pk)
    if r.stage!=1:
        # Preserve evidence and topology; the editor accepts reviewed status changes only for cards.
        try:
            from services.knowledge_runner import get_schema
            from services.knowledge import validate_item, validate_partial, knowledge_of, source_match
            proposed=json.loads(request.POST.get('payload',''))
            if r.stage!=2: raise ValueError('Для графа используйте редактор операций; произвольная замена связей пока не поддерживается.')
            if not isinstance(proposed,dict) or not isinstance(proposed.get('cards'),list): raise ValueError('Требуется cards.')
            original={c['id']:c for c in r.payload['cards']}
            if len(proposed['cards'])!=len(original) or set(c['id'] for c in proposed['cards'])!=set(original): raise ValueError('Идентификаторы карточек нельзя менять.')
            schema=get_schema(r.target)
            for c in proposed['cards']:
                prev=original[c['id']]
                for key in ('id','chunk_id','source_matches','quote','statement_type'):
                    if c.get(key)!=prev.get(key): raise ValueError('Происхождение и тип карточки нельзя перезаписывать.')
                if c.get('knowledge') is not None:
                    if c['statement_type']!='source_recommendation': raise ValueError('Результат исследования не является рекомендацией.')
                    validate_item(c['knowledge'],schema)
                    from services.knowledge import norm
                    if norm(c['knowledge']['source_quote']) not in norm(c['quote']): raise ValueError('Цитата отсутствует в источнике.')
                validate_partial(c.get('partial_knowledge') or {},schema)
                if c.get('review_status') not in ('UNVERIFIED','EXPERT_CONFIRMED','REJECTED','SUPPORTED_BY_MODEL'): raise ValueError('Недопустимый статус.')
                changed=any(c.get(k)!=prev.get(k) for k in ('statement','knowledge','partial_knowledge'))
                if c.get('review_status')=='SUPPORTED_BY_MODEL' and (changed or prev['review_status']!='SUPPORTED_BY_MODEL'): c['review_status']='UNVERIFIED'
                if c.get('review_status')=='EXPERT_CONFIRMED' and not c['source_matches']: raise ValueError('Нет подтверждённой страницы.')
            payload=copy.deepcopy(r.payload); payload['cards']=proposed['cards']
            new,active=save_version(r.target,r.stage,payload,'manual',r.status,expected_head=r.pk)
            return redirect('result',pk=new.pk)
        except (ValueError,TypeError,KeyError) as exc: return HttpResponseBadRequest(str(exc))
        except Exception as exc: return HttpResponseBadRequest(str(exc))
    payload=copy.deepcopy(r.payload)
    for c in payload['chunks']:
        key='chunk_'+c['chunk_id']
        if key in request.POST:
            original=c['chunk']; new=request.POST[key]
            if original!=new:
                c.setdefault('metadata',{})['manual_edit']=True
                c['chunk']=new; c['char_count']=len(new); c['token_count_estimate']=None
            c.setdefault('metadata',{})['excluded']=request.POST.get('exclude_'+c['chunk_id'])=='on'
    try: new,active=save_version(r.target,1,payload,'manual',r.status,expected_head=r.pk)
    except ValueError as exc: return HttpResponseBadRequest(str(exc))
    return redirect('result',pk=new.pk)

@require_POST
@transaction.atomic
def activate(request,pk):
    r=get_object_or_404(StageResult,pk=pk)
    if r.target.runs.filter(status__in=['QUEUED','RUNNING']).exists(): return HttpResponseBadRequest('Обработка ещё выполняется.')
    if r.stage>1 and not StageHead.objects.filter(target=r.target,stage=r.stage-1,result_id=r.input_result_id,stale=False).exists(): return HttpResponseBadRequest('Предыдущая версия результата больше не актуальна.')
    StageHead.objects.update_or_create(target=r.target,stage=r.stage,defaults={'result':r,'stale':False})
    StageHead.objects.filter(target=r.target,stage__gt=r.stage).update(stale=True)
    return redirect('target',pk=r.target_id)

@require_safe
def result_json(request,pk):
    r=get_object_or_404(StageResult,pk=pk)
    response=JsonResponse(r.payload,json_dumps_params={'ensure_ascii':False,'indent':2})
    response['Content-Disposition']=f'attachment; filename="stage-{r.stage}-v{r.version}.json"'
    return response

@require_safe
def run(request,pk):
    r=get_object_or_404(PipelineRun,pk=pk)
    return render(request,'core/run.html',{'run':r,'logs':r.logs.order_by('pk')})

@require_POST
def cancel(request,pk):
    r=get_object_or_404(PipelineRun,pk=pk)
    if not PipelineRun.objects.filter(pk=pk,status='QUEUED').update(status='CANCELLED',finished_at=timezone.now()):
        PipelineRun.objects.filter(pk=pk,status='RUNNING').update(cancel_requested=True)
    return redirect('run',pk=pk)
