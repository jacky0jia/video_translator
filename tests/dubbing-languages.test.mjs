import test from 'node:test';
import assert from 'node:assert/strict';
import { dubbingLanguages, selectedDubbingLanguage } from '../app/frontend/src/utils/dubbingLanguages.js';
test('saved manuscripts remain available independently of upstream translations',()=>{
 assert.deepEqual(dubbingLanguages({translations:{Chinese:'zh.json'},dubbing_documents:{English:{path:'en-draft.json'},source:{path:'source-draft.json'},French:{history:['old.json']}}}),['Chinese','English','source']);
 assert.deepEqual(dubbingLanguages({dubbing_documents:{source:{path:'draft.json'}}}),['source']);
});
test('language selection survives upstream removal and defaults to available target',()=>{
 const task={task_id:'A',target_lang:'English,Chinese',translations:{Chinese:'zh.json',English:'en.json'},dubbing_documents:{English:{path:'draft.json'}}};
 assert.equal(selectedDubbingLanguage(task,{}),'English');
 assert.equal(selectedDubbingLanguage({...task,translations:{}},{taskId:'A',language:'English'}),'English');
 assert.equal(selectedDubbingLanguage({...task,task_id:'B'},{taskId:'A',language:'Chinese'}),'English');
});
