// Isolated browser acceptance fixture; run with the existing browser test harness.
async page => {
  await page.addInitScript(()=>localStorage.setItem('app_lang','en'));
  const task={task_id:'documents',filename:'documents.mp4',status:'completed',target_lang:'Chinese',translations:{Chinese:'/static/output/zh.json',English:'/static/output/en.json'},translation_path:'/static/output/zh.json',transcription_path:'/static/output/src.json'};
  const docs={Chinese:{revision:'zh1',rows:[{index:0,target_text:'Generated script',source_text:'Original text',start:0,end:2}],audio_status:'missing'},English:{revision:'en1',rows:[{index:0,target_text:'English draft',start:0,end:2}],audio_status:'unknown'}};
  const writes=[];
  await page.route('**/api/**',async route=>{
    const path=route.request().url().replace(/^https?:\/\/[^/]+/,'').split('?')[0];
    if(path==='/api/tasks') return route.fulfill({json:{tasks:[task]}});
    if(path==='/api/tasks/documents') return route.fulfill({json:{task}});
    if(path.includes('/documents/') && path.includes('/dubbing')) {
      const language=decodeURIComponent(path.match(/\/documents\/([^/]+)\/dubbing(?:\/from-source)?$/)[1]);
      if(route.request().method()!=='GET'){
        const body=route.request().postDataJSON(); writes.push({language,body});
        if(body.expected_revision!==docs[language].revision) return route.fulfill({status:409,json:{detail:'Conflict'}});
        docs[language]=path.endsWith('from-source') ? {revision:'zh1',rows:[{index:0,target_text:'Generated script',source_text:'Original text',start:0,end:2}],audio_status:'missing'} : {...docs[language],revision:'zh2',rows:docs[language].rows.map(row=>({...row,...body.rows.find(edit=>edit.index===row.index)}))};
      }
      return route.fulfill({json:docs[language]});
    }
    return route.fulfill({json:{}});
  });
  await page.route('**/static/output/*.json',route=>route.fulfill({json:{segments:[{start:0,end:2,text:'Original text'}]}}));
  await page.goto('http://127.0.0.1:42817');
  await page.getByText('documents.mp4',{exact:true}).click();
  await page.getByRole('radio',{name:'Dubbing',exact:true}).check();
  if(await page.getByRole('button',{name:'Generate dubbing script from source',exact:true}).count()) throw Error('Unexpected generation shortcut');
  await page.getByRole('button',{name:'Target #1',exact:true}).click();
  await page.locator('textarea').fill('Independent draft');
  await page.getByRole('button',{name:'Save',exact:true}).click();
  await page.getByRole('button',{name:'Target #1',exact:true}).filter({hasText:'Independent draft'}).waitFor();
  if(writes[0].body.rows[0].target_text!=='Independent draft' || writes[0].body.rows[0].start!==undefined) throw Error('Wrong manuscript save');
  if(await page.locator('video').count()!==1 || !await page.locator('video').evaluate(v=>v.muted)) throw Error('Fallback must retain muted preview video');
  if(await page.getByRole('button',{name:'Edit time #1'}).count()) throw Error('Missing audio allowed timing edit');
  await page.getByRole('combobox',{name:'Language',exact:true}).selectOption('English');
  await page.getByRole('button',{name:'Target #1',exact:true}).filter({hasText:'English draft'}).waitFor();
  if(await page.getByRole('button',{name:'Target #1',exact:true}).filter({hasText:'Independent draft'}).count()) throw Error('Language draft leaked');
  return {writes:writes.length,languageIsolation:true};
}
