"""Conservative preliminary grade support for the supplied 103n edition.
Only explicit study design quotes are accepted; no imputed UUR A/B.
"""
from .knowledge import norm, source_match

DESIGNS = ('meta_analysis_rct','systematic_review_rct','rct','meta_analysis_diagnostic',
           'diagnostic_with_reference','diagnostic_without_reference','cohort','case_control',
           'non_comparative','case_series','case_report','expert_opinion')
# Some diagnostic designs and non-RCT reviews are not uniquely mapped by the supplied enum.
# Leave unknown rather than using treatment scale for them.
TREATMENT={'meta_analysis_rct':1,'systematic_review_rct':2,'rct':2,'cohort':3,
           'case_control':4,'non_comparative':4,'case_series':4,'case_report':4,'expert_opinion':5}
DIAGNOSTIC={'meta_analysis_diagnostic':1,'diagnostic_with_reference':2,'expert_opinion':5}


def methodology_context(source_payload, budget=15000):
    chunks=source_payload.get('chunks',[]); selected=[]
    markers=('method','material','метод','материал','design','study population','методолог','abstract','резюме')
    candidates=[c for c in chunks if c.get('chunk_type') in ('text','front_matter') and not c.get('metadata',{}).get('excluded') and any(m in ' '.join(c.get('section_path',[])).lower() for m in markers)]
    if not candidates:candidates=[c for c in chunks if c.get('chunk_type') in ('text','front_matter') and not c.get('metadata',{}).get('excluded')][:5]
    size=0
    for c in candidates:
        text=c.get('chunk','');n=len(text.encode())
        if size+n>budget: continue
        selected.append({'chunk_id':c['chunk_id'],'pages':c.get('pages',[]),'section_path':c.get('section_path',[]),'text':text});size+=n
    return selected


def validate_design(proposal,context,source_payload):
    design=proposal.get('study_design');quote=proposal.get('quote');cid=proposal.get('chunk_id')
    if design is None:return None
    if design not in DESIGNS or not isinstance(quote,str) or not quote.strip():raise ValueError('Невалидный дизайн исследования.')
    c=next((x for x in context if x['chunk_id']==cid),None)
    if not c or norm(quote) not in norm(c['text']):raise ValueError('Цитата о дизайне отсутствует в методологическом фрагменте.')
    matches=source_match(quote,source_payload.get('pages',[]),c['pages'])
    if not matches:raise ValueError('Цитата о дизайне не найдена на указанной странице.')
    # Diagnostic mapping is only safe if the model explicitly identifies the independent reference standard.
    if design in ('meta_analysis_diagnostic','diagnostic_with_reference') and proposal.get('independent_reference_confirmed') is not True: return None
    if design=='cohort' and proposal.get('prospective_comparative_confirmed') is not True:return None
    if design=='meta_analysis_rct' and proposal.get('only_rct_pooled_confirmed') is not True:return None
    if design=='systematic_review_rct' and proposal.get('only_rct_no_pooling_confirmed') is not True:return None
    return {'study_design':design,'quote':quote,'pages':matches,'chunk_id':cid,'reason':str(proposal.get('reason','')),'status':'MODEL_PROPOSED'}


def apply_preliminary_grade(candidate, verdict, by_id, conflicted):
    """Returns a provisional grade, or leaves both unknown. Never overwrites original source grades."""
    proposal=verdict.get('grading');
    if candidate.get('review_status')!='SUPPORTED_BY_MODEL' or 'INCOMPLETE_PICO' in candidate.get('review_flags',[]) or not isinstance(proposal,dict):return
    refs=proposal.get('grade_refs'); udd=proposal.get('udd'); rationale=proposal.get('rationale')
    if not isinstance(refs,list) or not refs or len(refs)!=len(set(refs)) or not set(refs)<=set(candidate['evidence_refs']) or type(udd) is not int or not isinstance(rationale,str) or not rationale.strip() or proposal.get('direct_evidence') is not True:return
    if set(candidate['evidence_refs']) & conflicted:return
    mapping=DIAGNOSTIC if candidate['intervention']['scale_ref']=='udd_diagnostic' else TREATMENT
    levels=[]
    for eid in refs:
        e=by_id[eid];design=(e.get('design_evidence') or {}).get('study_design'); level=mapping.get(design)
        if level is None:return
        levels.append(level)
    if udd!=min(levels):return
    candidate['udd']=udd;candidate['grade_rationale']='Предварительная оценка по явному дизайну непосредственно относящихся источников. '+rationale
    candidate['grade_evidence_refs']=refs
    candidate['review_flags'].append('PROVISIONAL_UDD')
    # The supplied methodical material permits only C with UDD 4/5. No A/B without appraisal.
    if udd in (4,5) and proposal.get('uur')=='C':
        candidate['uur']='C';candidate['review_flags'].append('PROVISIONAL_UUR')
