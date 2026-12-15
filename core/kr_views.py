from django.db import IntegrityError,transaction
from django.shortcuts import get_object_or_404,redirect,render
from django.http import JsonResponse,HttpResponseBadRequest
from django.views.decorators.http import require_http_methods,require_safe,require_POST
from django.utils import timezone
from core.models import Project,StageHead,RecommendationRun,RecommendationInput,RecommendationLog
from services.kr_builder import SECTIONS,ROUTABLE

@require_http_methods(['GET','POST'])
def recommendations(request,pk):
    p=get_object_or_404(Project,pk=pk);error=None
    heads=StageHead.objects.filter(target__project=p,stage=4,stale=False,result__status__in=['COMPLETED','PARTIAL','EMPTY']).select_related('result','target__document').defer('result__payload','target__document__content').order_by('target_id')
    if request.method=='POST':
        try:
            ids=request.POST.getlist('results'); sections=request.POST.getlist('sections')
            if not ids or not sections or not set(sections)<=set(SECTIONS):raise ValueError('Выберите графы и разделы.')
            with transaction.atomic():
                available=list(heads.filter(result_id__in=ids))
                if len(available)!=len(set(ids)):raise ValueError('Один из результатов больше неактуален. Обновите страницу.')
                if any(h.result.status=='PARTIAL' for h in available) and request.POST.get('allow_partial')!='on':raise ValueError('Подтвердите использование частично обработанных документов.')
                config={'sections':list(dict.fromkeys(sections)),'kr_meta':{'title':p.title,'year':timezone.now().year,'age_category':p.age_category,'icd_codes':p.icd_codes,'developer_org':p.developer_org},'normative_basis':'Приказ Минздрава России № 103н, редакция 28.09.2023 (заданная проектом)'}
                job=RecommendationRun.objects.create(project=p,configuration=config)
                for h in available:
                    d=h.target.document
                    source=h.result
                    while source.stage>1 and source.input_result_id:source=source.input_result
                    extracted=(source.payload.get('structured',{}).get('meta') or {}) if source.stage==1 else {}
                    meta={k:v for k,v in extracted.items() if v}
                    meta.update({k:v for k,v in d.metadata.items() if v and not (k=='title' and str(v).strip().lower() in ('untitled','unknown'))})
                    RecommendationInput.objects.create(run=job,result_id=h.result_id,metadata={'id':d.pk,'filename':d.filename,'sha256':d.sha256,'metadata':meta})
                RecommendationLog.objects.create(run=job,message='Создан запуск стадии 5',details={'result_ids':[h.result_id for h in available],'sections':sections})
            return redirect('kr_run',pk=job.pk)
        except (ValueError,TypeError,IntegrityError) as exc:error=str(exc) if not isinstance(exc,IntegrityError) else 'У проекта уже есть активный запуск стадии 5.'
    return render(request,'core/recommendations.html',{'project':p,'heads':heads,'sections':[{'id':k,'title':v,'default':k in ROUTABLE or k in ('1','literature')} for k,v in SECTIONS.items()],'runs':p.recommendation_runs.defer('payload').order_by('-pk'),'error':error})

@require_safe
def kr_run(request,pk):
    r=get_object_or_404(RecommendationRun,pk=pk);data=r.payload or {};ev={e['id']:e for e in data.get('evidence_units',[])};items={e['id']:e for e in data.get('recommendation_theses',[])+data.get('section_items',[])}
    sections=[{**s,'items':[{**items[i],'sources':[ev[j] for j in items[i]['evidence_refs'] if j in ev]} for i in s['item_ids'] if i in items]} for s in data.get('sections',[])]
    inputs=list(r.inputs.select_related('result','result__target__document').defer('result__payload','result__target__document__content'))
    current=set(StageHead.objects.filter(target__project=r.project,stage=4,stale=False).values_list('result_id',flat=True))
    return render(request,'core/kr_run.html',{'run':r,'sections':sections,'inputs':inputs,'stale':any(i.result_id not in current for i in inputs),'data':data,'logs':r.logs.order_by('-pk')[:100]})

@require_safe
def kr_json(request,pk):
    r=get_object_or_404(RecommendationRun,pk=pk)
    response=JsonResponse(r.payload,json_dumps_params={'ensure_ascii':False,'indent':2});response['Content-Disposition']=f'attachment; filename="kr-draft-{r.pk}.json"';return response

@require_POST
def kr_cancel(request,pk):
    r=get_object_or_404(RecommendationRun,pk=pk)
    if not RecommendationRun.objects.filter(pk=pk,status='QUEUED').update(status='CANCELLED',finished_at=timezone.now()):RecommendationRun.objects.filter(pk=pk,status='RUNNING').update(cancel_requested=True)
    return redirect('kr_run',pk=r.pk)
