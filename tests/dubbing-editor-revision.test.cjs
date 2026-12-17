const test=require('node:test'), assert=require('node:assert/strict'), fs=require('node:fs'),vm=require('node:vm');
const esbuild=require('../app/frontend/node_modules/esbuild');
function harness(){
 const cells=[],writes=[],toasts=[];let index=0,data={revision:'A',rows:[{index:0,target_text:'old',start:0.12345,end:1.23456}],audio_status:'current'};
 const react={useRef(v){return cells[index++] ||= {current:v};},useState(v){const n=index++;cells[n] ||= {value:v};return[cells[n].value,next=>cells[n].value=typeof next==='function'?next(cells[n].value):next];},useEffect(){index++;}};
 const helpers={exports:{}};vm.runInNewContext(esbuild.transformSync(fs.readFileSync('app/frontend/src/utils/documentEdit.js','utf8'),{format:'cjs'}).code,{module:helpers,exports:helpers.exports});
 const mod={exports:{}};vm.runInNewContext(esbuild.transformSync(fs.readFileSync('app/frontend/src/components/DubbingDocumentEditor.jsx','utf8'),{format:'cjs',jsx:'automatic',loader:'jsx'}).code,{module:mod,exports:mod.exports,require:name=>name==='react'?react:name==='react/jsx-runtime'?{jsx:(type,props)=>({type,props}),jsxs:(type,props)=>({type,props})}:name.includes('documentEdit')?helpers.exports:name.includes('useIndependentDocument')?{useIndependentDocument:()=>({data,status:'ready',mutate:async(method,body)=>{writes.push(body);if(body.expected_revision!==data.revision)throw Object.assign(new Error('Conflict'),{status:409});},reload(){}})}:name.includes('independentDocument')?{dubbedMedia:()=>null}:name.includes('I18nContext')?{useI18n:()=>({t:key=>key})}:{useToast:()=>message=>toasts.push(message)}});
 const flatten=node=>Array.isArray(node)?node.flatMap(flatten):node&&typeof node==='object'?[node,...flatten(node.props?.children)]:[];
 return {writes,toasts,setData(next){data={...data,...next};},render(){index=0;return flatten(mod.exports.default({task:{task_id:'A'},language:'Chinese'}));},find(type,predicate){return this.render().find(node=>node.type===type && predicate(node.props));}};
}
test('real dubbing editor pins draft A across B refresh and refuses repeated conflicting save',async()=>{
 const h=harness();h.find('button',p=>p.children==='old').props.onClick();
 h.find('textarea',()=>true).props.onChange({target:{value:'mine'}});
 h.setData({revision:'B',rows:[{index:0,target_text:'concurrent',start:0.12345,end:1.23456}]});
 await h.find('button',p=>p.children==='save').props.onClick();await new Promise(resolve=>setImmediate(resolve));
 assert.equal(h.writes[0].expected_revision,'A');assert.equal(h.writes[0].rows[0].target_text,'mine');
 assert.equal(h.find('textarea',()=>true).props.value,'mine');assert.equal(h.find('button',p=>p.children==='save').props.disabled,true);
});
test('real dubbing editor skips unchanged fractional timing and rejects stale changed timing',async()=>{
 const h=harness();h.find('button',p=>p['aria-label']==='editTime #1').props.onClick();
 await h.find('button',p=>p.children==='save').props.onClick();assert.equal(h.writes.length,0);
 h.find('button',p=>p['aria-label']==='editTime #1').props.onClick();h.find('input',p=>p['aria-label']==='startTime').props.onChange({target:{value:'0.2'}});
 h.setData({audio_status:'stale'});await h.find('button',p=>p.children==='save').props.onClick();assert.equal(h.writes.length,0);assert.equal(h.toasts.at(-1),'documentAudio_stale');
});
test('removed row after conflict keeps unsaved draft and cancel visible',async()=>{
 const h=harness();h.find('button',p=>p.children==='old').props.onClick();
 h.find('textarea',()=>true).props.onChange({target:{value:'keep this draft'}});
 h.setData({revision:'B'});await h.find('button',p=>p.children==='save').props.onClick();await new Promise(resolve=>setImmediate(resolve));
 h.setData({rows:[]});
 assert.equal(h.find('textarea',()=>true)?.props.value,'keep this draft');
 assert.equal(h.find('button',p=>p.children==='save'),undefined);
 h.find('button',p=>p.children==='cancel').props.onClick();
 assert.equal(h.find('textarea',()=>true),undefined);
 assert.equal(h.find('button',p=>p.children==='replaceDubbingDocument').props.disabled,false);
});
