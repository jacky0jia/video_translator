const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const vm = require('node:vm');
const esbuild = require('../app/frontend/node_modules/esbuild');
function harness() {
  const cells=[], effects=[], requests=[]; let index=0, view;
  const react={
    useRef(value){const n=index++;return cells[n] ||= {current:value};},
    useState(value){const n=index++;if(!(n in cells))cells[n]={value};return [cells[n].value, next=>{cells[n].value=typeof next==='function'?next(cells[n].value):next;}];},
    useEffect(fn,deps){const n=index++,old=cells[n];if(!old || deps.some((v,i)=>v!==old.deps[i])){cells[n]={deps};effects.push(()=>{old?.cleanup?.();cells[n].cleanup=fn();});}},
    useCallback(fn){index++;return fn;}
  };
  const mod={exports:{}};
  vm.runInNewContext(esbuild.transformSync(fs.readFileSync('app/frontend/src/hooks/useIndependentDocument.js','utf8'),{format:'cjs'}).code,{module:mod,exports:mod.exports,require:name=>name==='react'?react:{documentUrl:(id,lang,context)=>`${id}/${lang}/${context}`,requestDocument:(url,method,body)=>new Promise((resolve,reject)=>requests.push({url,method,body,resolve,reject}))}});
  return {requests,render(id='A',language='Chinese'){index=0;view=mod.exports.useIndependentDocument(id,language,'dubbing');while(effects.length)effects.shift()();return view;},unmount(){for(const cell of cells)cell?.cleanup?.();}};
}
const flush=()=>new Promise(resolve=>setImmediate(resolve));

test('absent document does not fetch or expose stale content and resumes when available',async()=>{
 const h=harness();let view=h.render(null);assert.equal(h.requests.length,0);assert.equal(view.status,'missing');assert.equal(view.data,null);
 h.render('A');h.requests[0].resolve({revision:'a',rows:[]});await flush();assert.equal(h.render('A').status,'ready');
 view=h.render(null);assert.equal(view.status,'missing');assert.equal(view.data,null);
 h.render('A');assert.equal(h.requests.length,2);h.requests[1].reject(new Error('broken existing file'));await flush();assert.equal(h.render('A').status,'error');
});
test('late language fetch and old save cannot replace the selected document',async()=>{
  const h=harness();h.render();h.requests[0].resolve({revision:'a',rows:[]});await flush();
  let a=h.render();const pending=a.mutate('PUT',{expected_revision:'a',rows:[]});
  h.render('A','English');h.requests[2].resolve({revision:'en',rows:[]});await flush();
  h.requests[1].resolve({revision:'late-zh',rows:[]});await pending;
  assert.equal(h.render('A','English').data.revision,'en');
  h.render('B');h.render('A','English');h.requests[3].resolve({revision:'late-B',rows:[]});h.requests[4].resolve({revision:'en-new',rows:[]});await flush();
  assert.equal(h.render('A','English').data.revision,'en-new');
});
test('conflict refreshes the selected document',async()=>{
  const h=harness();h.render();h.requests[0].resolve({revision:'a',rows:[]});await flush();
  const pending=h.render().mutate('PUT',{});h.requests[1].reject(Object.assign(new Error('conflict'),{status:409}));await assert.rejects(pending);
  h.render();assert.equal(h.requests.length,3);
  h.requests[2].resolve({revision:'updated',rows:[]});await flush();assert.equal(h.render().data.revision,'updated');
});


test('a save completing after unmount cannot publish or refresh another document',async()=>{
  const h=harness();h.render();h.requests[0].resolve({revision:'a',rows:[]});await flush();
  const pending=h.render().mutate('PUT',{});h.unmount();h.requests[1].resolve({revision:'late',rows:[]});await pending;
  assert.equal(h.render().data.revision,'a');
});


test('busy mutation does not reload or discard the current document',async()=>{
 const h=harness();h.render();h.requests[0].resolve({revision:'a',rows:[]});await flush();
 const pending=h.render().mutate('PUT',{});h.requests[1].reject(Object.assign(new Error('busy'),{status:409,code:'busy'}));await assert.rejects(pending);
 assert.equal(h.render().data.revision,'a');assert.equal(h.requests.length,2);
});
