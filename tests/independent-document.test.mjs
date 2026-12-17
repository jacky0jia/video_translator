import assert from 'node:assert/strict';
import test from 'node:test';
import { documentUrl, requestDocument, dubbedMedia } from '../app/frontend/src/utils/independentDocument.js';
test('document requests encode scope and carry optimistic revisions with minimal edits', async () => {
  assert.equal(documentUrl('a/b', 'Chinese', 'dubbing'), '/api/tasks/a%2Fb/documents/Chinese/dubbing');
  let captured;
  const fetcher = async (url, options) => { captured = {url, options}; return {ok:true,json:async()=>({revision:'next',rows:[]})}; };
  await requestDocument('/doc', 'PUT', {expected_revision:'r1',rows:[{index:0,target_text:''}]}, fetcher);
  assert.deepEqual(JSON.parse(captured.options.body), {expected_revision:'r1',rows:[{index:0,target_text:''}]});
});
test('conflicts are identified without exposing server paths', async () => {
  await assert.rejects(requestDocument('/doc','PUT',{},async()=>({ok:false,status:409,json:async()=>({detail:'C:\\private'})})), error=>error.status===409 && !error.message.includes('private'));
});
test('dubbing preview never falls back to source or mismatched old audio', () => {
  for(const audio_status of ['missing','unknown','stale']) assert.equal(dubbedMedia({audio_status,audio_path:'/static/output/old.wav'}), null);
  assert.equal(dubbedMedia({audio_status:'current',audio_path:'/static/output/current.wav'}), '/static/output/current.wav');
});

test('busy document rejection is typed without treating it as revision conflict',async()=>{
 await assert.rejects(requestDocument('/doc','PUT',{},async()=>({ok:false,status:409,headers:{get:()=> 'busy'},json:async()=>({detail:'Task running'})})),error=>error.status===409&&error.code==='busy');
});
