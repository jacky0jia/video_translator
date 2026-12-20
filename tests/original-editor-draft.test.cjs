const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),esbuild=require('../app/frontend/node_modules/esbuild');
function harness(){
 const cells=[],writes=[],displays=[],documentCalls=[],toasts=[];let mutationError=null; let task={task_id:'A',filename:'a.mp4',status:'completed',transcription_path:'source.json'}; const legacySegments=[{text:'wrong legacy text'}]; let status='ready'; let route='subtitles'; let index=0,data={revision:'A',rows:[{index:0,target_text:'translation',source_text:'source original',start:0,end:2}]};
 const react={useState(v){const n=index++;if(!(n in cells))cells[n]={value:typeof v==='function'?v():v};return[cells[n].value,next=>cells[n].value=typeof next==='function'?next(cells[n].value):next];},useRef(v){return cells[index++] ||= {current:v};},useEffect(){index++;},useLayoutEffect(){index++;},useCallback(fn){index++;return fn;},useMemo(fn,deps){const n=index++,old=cells[n];if(!old || deps.some((v,i)=>!Object.is(v,old.deps[i]))) cells[n]={deps,value:fn()};return cells[n].value;}};
 const req=name=>{
 if(name==='react')return react;
 if(name.includes('dubbingLanguages')){const mod={exports:{}};vm.runInNewContext(esbuild.transformSync(fs.readFileSync('app/frontend/src/utils/dubbingLanguages.js','utf8'),{format:'cjs'}).code,{module:mod,exports:mod.exports});return mod.exports;}
 if(name==='react/jsx-runtime')return{jsx:(type,props)=>({type,props}),jsxs:(type,props)=>({type,props})};
 if(name.includes('I18nContext'))return{useI18n:()=>({t:key=>key,lang:'en'})};
 if(name.includes('ToastContext'))return{useToast:()=>value=>toasts.push(value)};
 if(name.includes('useIndependentDocument'))return{useIndependentDocument:(id)=>{documentCalls.push(id);return {data,status,mutate:async(method,body)=>{writes.push(body);if(mutationError)throw mutationError;return data;}};}};
 if(name.includes('useSubtitleDocument'))return{useSubtitleDocument:()=>({segments:legacySegments,data:{},status:'ready'})};
 if(name.includes('subtitlePreviewLayout'))return{subtitlePreviewLayout:()=>({imageWidth:0,fontSize:18})};
 if(name.includes('subtitleDisplay'))return{buildSubtitleDisplay:tracks=>{displays.push(tracks);return{blocks:[],invalidRows:[]};},placeSubtitleBlocks:()=>[],subtitleBlocksAt:()=>[]};
 if(name.includes('transcriptionReview'))return{transcriptionReview:()=>[]};
 if(name.includes('dubbingReview'))return{dubbingReviewView:r=>({active:!!r,rows:r?.rows||[],issues:[]})};
 if(name.includes('subtitleReview'))return{subtitleReviewRows:()=>[]};
 return{};
 };
 const mod={exports:{}};const source=fs.readFileSync('app/frontend/src/components/VideoPreview.jsx','utf8').replace('function OriginalVideoPreview(', 'export function OriginalVideoPreview(');
 vm.runInNewContext(esbuild.transformSync(source,{format:'cjs',jsx:'automatic',loader:'jsx'}).code,{module:mod,exports:mod.exports,require:req});
 const flatten=node=>Array.isArray(node)?node.flatMap(flatten):node&&typeof node==='object'?[node,...flatten(node.props?.children)]:[];
 return{writes,displays,documentCalls,toasts,setError(error){mutationError=error;},mount(){this.render();for(const cell of cells)if(cell?.current===false)cell.current=true;},setMedia(video,audio){cells[0].current=video;cells[1].current=audio;},setRoute(value){route=value;},setTask(next){task=next;},setStatus(next){status=next;},setData(next){data={...data,...next};},render(){index=0;return flatten(mod.exports.OriginalVideoPreview({task,subtitleStyle:{},previewRoute:route}));},find(type,match){return this.render().find(n=>n.type===type&&match(n.props));}};
}
test('original editor keeps removed source-row draft and cancel outside current rows',()=>{
 const h=harness();h.find('span',p=>p['aria-label']==='source #1').props.onClick();
 h.find('textarea',()=>true).props.onChange({target:{value:'unsaved source'}});
 h.setData({revision:'B',rows:[]});
 assert.equal(h.find('textarea',p=>p['aria-label']==='documentUnsavedDraft')?.props.value,'unsaved source');
 assert.equal(h.find('button',p=>p.children==='save'),undefined);
 h.find('button',p=>p.children==='cancel').props.onClick();assert.equal(h.find('textarea',()=>true),undefined);
 assert.equal(h.writes.length,0);
});

test('loading document keeps derived preview tracks stable across renders',()=>{
 const h=harness();h.setStatus('loading');h.render();h.render();h.render();
 assert.equal(h.displays.length,1,'loading must not continually invalidate measurement layout');
});

test('upload without subtitles does not request a document or warn about absent tracks',()=>{
 const h=harness();h.setTask({task_id:'new',status:'transcribing'});h.setStatus('error');const nodes=h.render();
 assert.equal(h.documentCalls.at(-1),null);
 assert.equal(nodes.filter(n=>n.props?.['data-subtitle-load-error']).length,0);
});
test('existing source failure remains visible during transcription without phantom translation warning',()=>{
 const h=harness();h.setTask({task_id:'old',status:'transcribing',transcription_path:'broken.json'});h.setStatus('error');const nodes=h.render();
 assert.equal(h.documentCalls.at(-1),'old');
 assert.deepEqual(nodes.filter(n=>n.props?.['data-subtitle-load-error']).map(n=>n.props['data-subtitle-load-error']),['source']);
});


test('dubbing keeps unified video source reference and saves only manuscript',async()=>{
 const h=harness();h.setRoute('dubbing');h.setTask({task_id:'A',filename:'a.mp4',transcription_path:'source.json',target_lang:'Chinese'});
 assert.ok(h.find('video',()=>true));
 assert.equal(h.find('span',p=>p['aria-label']==='source #1'),undefined,'source must be read only in dubbing');
 h.find('span',p=>p['aria-label']==='target #1').props.onClick();
 h.find('textarea',()=>true).props.onChange({target:{value:'dub edit'}});
 await h.find('button',p=>p.children==='save').props.onClick();
 assert.equal(h.writes[0].rows[0].target_text,'dub edit');
 assert.equal(h.find('video',()=>true).props.muted,true,'original video fallback cannot masquerade as dubbed speech');
});

test('dubbing missing manuscript retains original source reference and refuses source edits',()=>{
 const h=harness();h.setRoute('dubbing');h.setTask({task_id:'A',filename:'a.mp4',transcription_path:'source.json',target_lang:'Chinese'});h.setData({revision:'0',rows:[]});
 assert.ok(h.find('span',p=>p.children==='wrong legacy text'));
 assert.equal(h.find('span',p=>p['aria-label']==='source #1'),undefined);
 assert.ok(h.find('video',()=>true));
});

test('dub-only language remains selectable and playback joins audio at video position',()=>{
 const h=harness();h.setRoute('dubbing');h.setTask({task_id:'A',filename:'a.mp4',transcription_path:'source.json',target_lang:'Korean,Chinese',dubbing_documents:{Chinese:{path:'dub.json'},source:{path:'source-dub.json'}}});
 h.setData({audio_status:'current',audio_path:'/static/output/voice.wav'});
 const nodes=h.render();const languages=nodes.filter(n=>n.type==='option').map(n=>n.props.value);assert.ok(languages.includes('Chinese'));assert.ok(languages.includes('source'));
 const audio={currentTime:0,play(){this.played=true;return Promise.resolve();}};h.setMedia({currentTime:42},audio);h.find('video',()=>true).props.onPlay();assert.equal(audio.currentTime,42);assert.equal(audio.played,true);
});

test('audio-only dub preview cannot unmute original video and offers audio controls',()=>{
 const h=harness();h.setRoute('dubbing');h.setTask({task_id:'A',filename:'a.mp4',transcription_path:'source.json',target_lang:'Chinese'});h.setData({audio_status:'current',audio_path:'/static/output/voice.wav'});
 const video={currentTime:0,muted:false,volume:.5},audio={volume:1};h.render();h.setMedia(video,audio);h.find('video',()=>true).props.onVolumeChange();assert.equal(video.muted,true);assert.equal(h.find('audio',()=>true).props.controls,true);
});
test('current raw dubbed video preserves normal native video controls after timing edit',()=>{
 const h=harness();h.setRoute('dubbing');h.setTask({task_id:'A',filename:'a.mp4',transcription_path:'source.json',target_lang:'Chinese',dubbing_documents:{Chinese:{path:'script.json',raw_video_path:'/static/output/raw-dub.mp4'}}});h.setData({audio_status:'current',audio_path:'/static/output/voice.wav'});
 const video=h.find('video',()=>true);assert.equal(video.props.src,'/static/output/raw-dub.mp4');assert.equal(video.props.muted,false);assert.equal(h.find('audio',()=>true),undefined);
 h.setData({audio_status:'current',audio_path:'/static/output/voice.wav',video_path:'/static/output/burned-dub.mp4'});
 assert.equal(h.find('video',()=>true).props.src,'/static/output/raw-dub.mp4');
});

test('unified preview survives empty startup and task selection clearing',()=>{
 const h=harness();h.setTask(null);assert.ok(h.find('section',()=>true));h.setTask({task_id:'A',filename:'a.mp4',transcription_path:'source.json',target_lang:'Chinese'});assert.ok(h.find('video',()=>true));h.setTask(null);assert.ok(h.find('section',()=>true));
});


test('processing blocks opening and saving without losing an open text draft', async()=>{
 const h=harness();h.mount();h.setRoute('dubbing');
 assert.equal(h.find('button',p=>p.children==='Generate dubbing script from source'),undefined);
 h.setTask({task_id:'A',status:'dubbing',dubbing_status:'processing'});
 assert.equal(h.find('p',p=>p.children==='documentBusyWait'),undefined);
 h.find('span',p=>p['aria-label']==='target #1').props.onClick();assert.equal(h.find('textarea',()=>true),undefined);
 assert.equal(h.toasts.at(-1),'documentBusyEdit');
 h.setTask({task_id:'A',status:'completed'});h.find('span',p=>p['aria-label']==='target #1').props.onClick();
 h.find('textarea',()=>true).props.onChange({target:{value:'my manuscript'}});
 h.setTask({task_id:'A',status:'dubbing',dubbing_status:'processing'});
 assert.equal(h.find('button',p=>p.children==='save').props.disabled,true);
 await h.find('button',p=>p.children==='save').props.onClick();assert.equal(h.writes.length,0);
 assert.equal(h.find('textarea',()=>true).props.value,'my manuscript');
 h.setTask({task_id:'A',status:'completed'});await h.find('button',p=>p.children==='save').props.onClick();
 assert.equal(h.writes[0].expected_revision,'A');assert.equal(h.writes[0].rows[0].target_text,'my manuscript');
});

test('busy 409 retains retryable draft and pinned revision; true conflict stays protected', async()=>{
 const h=harness();h.mount();h.setRoute('dubbing');h.find('span',p=>p['aria-label']==='target #1').props.onClick();
 h.find('textarea',()=>true).props.onChange({target:{value:'kept'}});
 h.setError(Object.assign(new Error('busy'),{status:409,code:'busy'}));
 await h.find('button',p=>p.children==='save').props.onClick();
 assert.equal(h.find('textarea',()=>true).props.value,'kept');assert.equal(Boolean(h.find('button',p=>p.children==='save').props.disabled),false);
 assert.equal(h.toasts.at(-1),'documentBusyWait');
 h.setError(null);await h.find('button',p=>p.children==='save').props.onClick();
 assert.equal(h.writes[1].expected_revision,'A');
 const c=harness();c.mount();c.setRoute('dubbing');c.find('span',p=>p['aria-label']==='target #1').props.onClick();c.find('textarea',()=>true).props.onChange({target:{value:'conflicted'}});
 c.setError(Object.assign(new Error('revision'),{status:409}));await c.find('button',p=>p.children==='save').props.onClick();
 assert.equal(c.find('button',p=>p.children==='save').props.disabled,true);assert.equal(c.find('textarea',()=>true).props.value,'conflicted');
});

test('timing links and highlights stay in the dubbing script',()=>{
 const h=harness();
 h.setTask({task_id:'A',filename:'a.mp4',target_lang:'Chinese',translations:{Chinese:'zh'},dubbing_review:{rows:[1]}});
 const notice=()=>h.find('div',p=>p['data-testid']==='dubbing-sync-notice');
 const marked=()=>h.find('tr',p=>p.id==='subtitle-row-1').props.className.includes('bg-rose');
 h.setRoute('dubbing');assert.ok(notice());assert.ok(marked());
 h.setRoute('subtitles');assert.equal(notice(),undefined);assert.equal(marked(),false);
 h.setData({rows:[{index:0,start:0,end:1,target_text:'场景ожи',character_review:true}]});
 assert.ok(h.find('div',p=>p['data-testid']==='character-review'));
 h.setRoute('dubbing');assert.ok(notice());assert.equal(h.writes.length,0);
});

test('shared passage spans only contiguous dubbing rows with identical source indices and text',()=>{
 const h=harness();
 h.setTask({task_id:'A',filename:'a.mp4',target_lang:'Chinese',translations:{Chinese:'zh'}});
 const rows=Array.from({length:7},(_,index)=>({index,start:index,end:index+1,
   source_text:index===5?'other':'shared',source_indices:index===4?[7]:[2,3],target_text:'translation '+index}));
 h.setData({rows});h.setRoute('dubbing');
 const cells=label=>h.render().filter(n=>n.type==='td'&&n.props['data-label']===label);
 assert.deepEqual(cells('source').map(n=>n.props.rowSpan),[4,1,1,1]);
 assert.equal(cells('target').length,7);
 h.find('span',p=>p['aria-label']==='target #4').props.onClick();
 assert.equal(h.find('textarea',()=>true).props.value,'translation 3');
 h.find('button',p=>p.children==='cancel').props.onClick();
 h.setRoute('subtitles');assert.equal(cells('source').length,7);
 assert.equal(h.writes.length,0);
});

test('review explanations can fold while character row jumps stay available',()=>{
 const h=harness();
 h.setTask({task_id:'A',filename:'a.mp4',target_lang:'Chinese',translations:{Chinese:'zh'}});
 h.setData({rows:[{index:0,start:0,end:1,target_text:'line',character_review:true}]});
 const note=h.find('div',p=>p['data-testid']==='character-review');
 const [details,links]=note.props.children;
 assert.equal(details.type,'details');
 assert.equal(details.props.open,undefined);
 assert.equal(details.props.children[0].type,'summary');
 assert.equal(links.props.children[0].type,'button');
 links.props.children[0].props.onClick();
 assert.equal(h.writes.length,0);
});
