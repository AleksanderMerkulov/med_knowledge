(() => {
  'use strict';
  const $=id=>document.getElementById(id), data=$('graph-data'); if(!data)return;
  const graphs=JSON.parse(data.textContent), select=$('graph-select'), filter=$('graph-filter'), claim=$('graph-claim'), type=$('graph-type');
  const names={source_fragment:"Цитата",knowledge_type:"Тип знания",synonym:"Синоним",has_type:"Тип",mentions:"Упоминает",causes:"Причина",has_symptom:"Симптом",has_subtype:"Подтип",diagnosed_by:"Диагностика",treated_by:"Лечение",indicated_for:"Показание",contraindicated_for:"Противопоказание",precedes:"Предшествует",requires:"Требует",has_outcome:"Исход",supported_by:"Подтверждается",contradicts:"Противоречит",cites:"Цитирует",knowledge_item:'Утверждение',method:'Метод',diagnosis:'Диагноз',patient_group:'Популяция',goal:'Цель',conditions:'Условие',contraindications:'Противопоказание',duplicate_group:'Группа повторов',conflict:'Противоречие',clinical_context:'Клинический контекст',population_context:'Популяция',stated_goal:'Указанная цель',application_context:'Условие применения',stated_contraindication:'Указанное противопоказание',group_member:'Участник группы',conflict_member:'Участник конфликта'};
  const palette={knowledge_item:'#64748b',method:'#087f83',diagnosis:'#7255a8',patient_group:'#975d1f',goal:'#357f48',conditions:'#2765a3',contraindications:'#b45309',conflict:'#b91c1c',duplicate_group:'#0e7490'};
  const label=t=>names[t]||t, current=()=>graphs.find(g=>g.key===select.value)||graphs[0]; let cy=null, timer=null;
  function inspect(d){const el=$('graph-inspector');el.replaceChildren();const h=document.createElement('strong');h.textContent=label(d.type);el.append(h);const p=document.createElement('p');p.textContent=d.fullLabel||d.label||label(d.type);el.append(p);const pre=document.createElement('pre');pre.textContent=JSON.stringify(d,null,2);el.append(pre);for(const id of d.claim_ids||[]){const a=document.createElement('a');a.className='btn btn-sm btn-outline-primary d-block text-wrap mb-1';a.href='#card-'+id;a.textContent='Карточка '+id; a.addEventListener('click',()=>{const c=$('card-'+id);if(c)c.open=true;});el.append(a);}}
  function render(){const g=current();if(!g)return;const q=filter.value.trim().toLocaleLowerCase(), cid=claim.value, t=type.value;
    const nodes=g.nodes||[], edges=g.edges||[], byId=new Map(nodes.map(n=>[n.id,n]));
    let candidates=nodes.filter(n=>(!cid||(n.claim_ids||[]).includes(cid))&&(!t||n.type===t)&&(!q||[n.label,n.type,n.id].join(' ').toLocaleLowerCase().includes(q)));
    const chosen=new Set(candidates.map(n=>n.id));
    if(q||t){const seed=new Set(chosen);for(const e of edges){if(cid&&!(e.claim_ids||[]).includes(cid))continue;if(seed.has(e.source)||seed.has(e.target)){chosen.add(e.source);chosen.add(e.target);}}}
    if($('graph-mode').value==='entities'&&!cid&&!q&&!t){
      // Hide claim hubs only where structured entities exist; preserve unstructured assertions.
      const attached=new Set(edges.filter(e=>byId.get(e.source)?.type==='knowledge_item'&&byId.get(e.target)?.type!=='knowledge_item').map(e=>e.source));
      const overlays=new Set(edges.filter(e=>['group_member','conflict_member'].includes(e.type)).map(e=>e.target));
      for(const id of attached){if(!overlays.has(id))chosen.delete(id);}
    }
    const ns=nodes.filter(n=>chosen.has(n.id)), es=edges.filter(e=>chosen.has(e.source)&&chosen.has(e.target)&&byId.has(e.source)&&byId.has(e.target)&&(!cid||(e.claim_ids||[]).includes(cid)));
    $('graph-count').textContent=`${ns.length}/${nodes.length} узлов · ${es.length}/${edges.length} связей`;
    $('graph-notice').textContent=''; if(cy){cy.destroy();cy=null;}
    const area=$('graph-canvas');area.replaceChildren();
    if(!ns.length){$('graph-notice').textContent='Нет узлов в выбранном представлении.';return;}
    if(ns.length>700||es.length>2500){$('graph-notice').textContent='Слишком большой граф для одного экрана. Выберите тип, чанк или утверждение. Полные данные сохранены.';return;}
    if(typeof window.cytoscape!=='function'){
      $('graph-notice').textContent='Cytoscape.js не загрузился. Проверьте CDN; доступен резервный список связей.';
      const list=document.createElement('div');list.className='p-3 overflow-auto h-100';for(const n of ns){const a=document.createElement('button');a.type='button';a.className='btn btn-sm btn-outline-secondary m-1';a.textContent=label(n.type)+': '+n.label;a.onclick=()=>inspect(n);list.append(a);}for(const e of es){const b=document.createElement('button');b.type='button';b.className='btn btn-sm btn-light border d-block text-start mb-1';b.textContent=`${byId.get(e.source).label} → ${label(e.type)} → ${byId.get(e.target).label}`;b.onclick=()=>inspect(e);list.append(b);}area.append(list);return;
    }
    const elements=[...ns.map(n=>({data:{...n,fullLabel:String(n.label),label:String(n.label).slice(0,100),color:palette[n.type]||'#607286'}})),...es.map(e=>({data:{...e,label:label(e.type)}}))];
    cy=window.cytoscape({container:area,elements,minZoom:.035,maxZoom:3,style:[
      {selector:'node',style:{'background-color':'data(color)','label':'data(label)','font-size':11,'color':'#233247','text-wrap':'wrap','text-max-width':130,'text-valign':'bottom','text-margin-y':6,'width':32,'height':32,'border-width':1,'border-color':'#fff'}},
      {selector:'node[type="knowledge_item"]',style:{'shape':'round-rectangle','width':18,'height':18,'font-size':9,'text-max-width':100}},
      {selector:'node[type="conflict"], node[type="duplicate_group"]',style:{'shape':'diamond'}},
      {selector:'edge',style:{'curve-style':'bezier','width':1.4,'line-color':'#94a3b8','target-arrow-color':'#94a3b8','target-arrow-shape':'triangle','arrow-scale':.75,'label':$('graph-labels').checked?'data(label)':'','font-size':9,'text-background-color':'#fff','text-background-opacity':.9,'text-background-padding':2}},
      {selector:'edge[type="clinical_context"], edge[type="population_context"], edge[type="stated_goal"], edge[type="application_context"], edge[type="stated_contraindication"]',style:{'line-color':'#0f766e','target-arrow-color':'#0f766e','width':2}},
      {selector:'edge[status="REVIEW_REQUIRED"]',style:{'line-style':'dashed','line-color':'#b45309'}},
      {selector:'edge[type="conflict_member"]',style:{'line-style':'dashed','line-color':'#b91c1c','target-arrow-color':'#b91c1c'}},
      {selector:':selected',style:{'border-width':3,'border-color':'#2563eb','line-color':'#2563eb','target-arrow-color':'#2563eb'}},
      {selector:'.dim',style:{'opacity':.12}}
    ],layout:{name:$('graph-layout').value,animate:false,padding:55,randomize:true,idealEdgeLength:105,nodeRepulsion:9000,componentSpacing:120,spacingFactor:1.35}});
    cy.on('tap','node,edge',evt=>{const el=evt.target;inspect(el.data());cy.elements().removeClass('dim');if(el.isNode())cy.elements().difference(el.closedNeighborhood()).addClass('dim');});cy.on('tap',e=>{if(e.target===cy)cy.elements().removeClass('dim');});
  }
  function reset(){const g=current();claim.replaceChildren(new Option('Все',''));for(const n of g.nodes.filter(n=>n.type==='knowledge_item'))claim.add(new Option(String(n.label).slice(0,100),n.id));type.replaceChildren(new Option('Все типы',''));for(const t of [...new Set(g.nodes.map(n=>n.type))].sort())type.add(new Option(label(t),t));filter.value='';render();}
  if(graphs.some(g=>g.nodes.some(n=>n.type==='knowledge_type')))$('graph-mode').value='all';select.addEventListener('change',reset);claim.addEventListener('change',render);type.addEventListener('change',render);$('graph-layout').addEventListener('change',render);$('graph-mode').addEventListener('change',render);filter.addEventListener('input',()=>{clearTimeout(timer);timer=setTimeout(render,250);});$('graph-labels').addEventListener('change',()=>{if(cy)cy.edges().style('label',$('graph-labels').checked?'data(label)':'');});
  $('graph-fit').onclick=()=>{if(cy)cy.fit(undefined,50);};$('graph-zoom-in').onclick=()=>{if(cy)cy.zoom({level:Math.min(3,cy.zoom()*1.25),renderedPosition:{x:cy.width()/2,y:cy.height()/2}});};$('graph-zoom-out').onclick=()=>{if(cy)cy.zoom({level:Math.max(.035,cy.zoom()/1.25),renderedPosition:{x:cy.width()/2,y:cy.height()/2}});};$('graph-full').onclick=async()=>{if(document.fullscreenElement){await document.exitFullscreen();}else if($('graph-panel').requestFullscreen){await $('graph-panel').requestFullscreen();}};document.addEventListener('fullscreenchange',()=>{if(cy){cy.resize();cy.fit(undefined,50);}});reset();
})();
