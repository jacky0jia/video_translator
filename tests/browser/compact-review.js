// Exercise the built preview without reading or modifying real tasks.
async page => {
  await page.addInitScript(() => localStorage.setItem('app_lang', 'zh'));
  const task = { task_id:'compact', filename:'Exploring the lost city with friends – Episode 12.mp4',
    created_at:'2026-12-19T10:00:00', status:'completed', target_lang:'Chinese',
    translations:{Chinese:'/static/output/zh.json'}, translation_path:'/static/output/zh.json',
    transcription_path:'/static/output/src.json', last_process_route:'subtitles' };
  const rows = Array.from({length:24}, (_,index) => ({
    index, start:index*4, end:index*4+3.5, source_text:'We made it to the city gates.',
    target_text:'我们终于到了城门口。', character_review:index === 2,
  }));
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    const json = path === '/api/tasks' ? {tasks:[task]} : path === '/api/tasks/compact' ? {task}
      : path.endsWith('/translation') ? {revision:'a',rows} : {};
    return route.fulfill({json});
  });
  await page.route('**/static/output/*.json', route => route.fulfill({json:{segments:rows.map(r=>({...r,text:r.source_text}))}}));
  await page.goto('http://127.0.0.1:42817');
  const title = page.locator('.app-task-card').getByText(task.filename, {exact:true});
  await title.click();
  if (await title.getAttribute('title') !== task.filename) throw Error('Full filename unavailable');
  const note = page.getByTestId('character-review');
  await note.waitFor();
  if (await note.locator('p').isVisible() || (await note.boundingBox()).height > 55) throw Error('Review not compact');
  await note.getByRole('button', {name:'#3'}).click();
  await page.waitForFunction(() => document.activeElement.id === 'subtitle-row-3');
  await note.locator('summary').click();
  await note.locator('p').waitFor();
  await note.locator('summary').click();
  const cell = page.locator('#subtitle-row-1 td:last-child span').first();
  if (await cell.evaluate(el=>getComputedStyle(el).color) !== 'rgb(120, 53, 15)') throw Error('Target color');
  await page.evaluate(()=>document.documentElement.classList.add('dark'));
  if (await cell.evaluate(el=>getComputedStyle(el).color) !== 'rgb(253, 224, 71)') throw Error('Dark target color');
  await page.evaluate(()=>document.documentElement.classList.remove('dark'));
  return ['filename','compact','jump','expand','contrast'];
}
