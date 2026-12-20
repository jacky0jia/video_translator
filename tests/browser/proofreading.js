// Run against the built frontend with the browser acceptance harness.
async page => {
  await page.addInitScript(() => localStorage.setItem('app_lang', 'en'));
  const task = { task_id:'proof', filename:'proof.mp4', status:'completed', target_lang:'Chinese',
    translations:{Chinese:'/static/output/zh.json'}, translation_path:'/static/output/zh.json',
    transcription_path:'/static/output/src.json', last_process_route:'subtitles' };
  const doc = { revision:'a', rows:[{index:0,start:0,end:2,source_text:'Source text',target_text:'Original'}] };
  const writes = [];
  await page.route('**/api/**', async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === '/api/tasks') return route.fulfill({json:{tasks:[task]}});
    if (path === '/api/tasks/proof') return route.fulfill({json:{task}});
    if (path.endsWith('/translation/proof/json')) {
      if (request.method() === 'GET') return route.fulfill({body:'{}',headers:{'Content-Disposition':'attachment; filename="test.json"'}});
      return route.fulfill({json:{revision:'a',rows:[{index:0,target_text:'Revised'}]}});
    }
    if (path.endsWith('/translation')) {
      if (request.method() === 'PUT') {
        const body = request.postDataJSON();
        if (body.expected_revision !== doc.revision) throw Error('Stale revision');
        writes.push(body);
        doc.rows[0].target_text = body.rows[0].target_text;
        doc.revision += '1';
      }
      return route.fulfill({json:doc});
    }
    return route.fulfill({json:{}});
  });
  await page.route('**/static/output/*.json', route => route.fulfill({json:{segments:[{start:0,end:2,text:'Original'}]}}));
  await page.goto('http://127.0.0.1:42817');
  await page.getByText('proof.mp4',{exact:true}).click();
  const click = name => page.getByRole('button',{name,exact:true}).click();
  await click('Bilingual review');
  const download = page.waitForEvent('download');
  await click('JSON');
  if (!(await download).suggestedFilename().endsWith('test.json')) throw Error('Missing download');
  await page.locator('dialog input[type=file]').setInputFiles({name:'edited.json',mimeType:'application/json',buffer:Buffer.from('{}')});
  await page.locator('dialog ins').filter({hasText:'Revised'}).waitFor();
  if (writes.length || await page.locator('dialog del').innerText() !== 'Original') throw Error('Preview changed text');
  await click('Apply changes');
  await click('Undo last import');
  await click('Restore text');
  await page.getByText('Previous text restored.').waitFor();
  if (writes.length !== 2 || doc.rows[0].target_text !== 'Original') throw Error('Undo failed');
  await click('Close');
  return ['download','preview','apply','restore'];
}
