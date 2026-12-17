import test from 'node:test';
import assert from 'node:assert/strict';
import { openDocumentEdit, documentEditChanges } from '../app/frontend/src/utils/documentEdit.js';
test('draft keeps displayed revision and original row after refresh',()=>{
 const row={index:0,target_text:'A',source_text:'source',start:0.12345,end:1.23456};
 const draft=openDocumentEdit({revision:'A'},row,'text','0.12','1.23');
 const refreshed={revision:'B',rows:[{...row,target_text:'B'}]};
 row.target_text='mutated';
 assert.equal(draft.revision,'A');assert.equal(draft.original.target_text,'A');
 assert.deepEqual(documentEditChanges({...draft,value:'mine'},refreshed.audio_status),{target_text:'mine'});
});
test('unchanged displayed or numerically identical timing is a no-op without rounding',()=>{
 const row={index:0,start:0.12345,end:1.23456,target_text:'A'};
 const draft=openDocumentEdit({revision:'A'},row,'time','0.12','1.23');
 assert.deepEqual(documentEditChanges(draft,'stale'),{});
 assert.deepEqual(documentEditChanges({...draft,start:'0.123450',end:'1.234560'},'current'),{});
 assert.throws(()=>documentEditChanges({...draft,start:'0.2'},'stale'),/audio/);
 assert.deepEqual(documentEditChanges({...draft,start:'0.2'},'current'),{start:0.2,end:1.23456});
});
test('changed dubbing timing requires explicit current status, while noops remain harmless',()=>{
 const edit=openDocumentEdit({revision:'a'},{index:0,start:0,end:2,target_text:'a'},'time');
 assert.deepEqual(documentEditChanges(edit),{});
 for(const status of [undefined,null,'missing','unknown','stale'])assert.throws(()=>documentEditChanges({...edit,start:'1'},status),/audio/);
});
