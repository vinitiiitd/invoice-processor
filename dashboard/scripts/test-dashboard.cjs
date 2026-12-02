// Real-browser acceptance checks; no mocked API responses.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {chromium,request}=require(process.env.PLAYWRIGHT_NODE_MODULE||'playwright');
const base=(process.env.DASHBOARD_URL||'http://127.0.0.1:3001').replace('://localhost:', '://127.0.0.1:');
const root=path.resolve(__dirname,'../..'),fixtures=path.join(root,'extraction-api/test_fixtures');
const output=process.env.DASHBOARD_TEST_OUTPUT||path.join(root,'tmp/day5/browser-tests');fs.mkdirSync(output,{recursive:true});
const statePath=path.join(output,'requests.json'),mode=process.argv[2];
(async()=>{
 const browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH?{executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH}:{})});
 const context=await browser.newContext({httpCredentials:{username:process.env.REVIEW_USERNAME||'reviewer',password:process.env.REVIEW_PASSWORD||''},viewport:{width:1440,height:1050}});
 context.setDefaultTimeout(30000);context.setDefaultNavigationTimeout(30000);
 const page=await context.newPage(),errors=[];page.on('pageerror',e=>errors.push(e.message));page.on('console',m=>{if(m.type()==='error')errors.push(m.text())});
 const state=fs.existsSync(statePath)?JSON.parse(fs.readFileSync(statePath,'utf8')):{};
 const get=async p=>{const r=await context.request.get(base+p);assert.equal(r.status(),200,p);return r.json()};
 if(mode==='upload'){
  const initial=await get('/api/invoices');assert(initial.total===0||(process.env.DASHBOARD_RESUME==='1'&&initial.total===Object.keys(state).length),'Use a fresh test deployment; explicitly resume only this interrupted test run.');
  const manifest=JSON.parse(fs.readFileSync(path.join(fixtures,'manifest.json')));
  for(const record of manifest){
   if(process.env.DASHBOARD_RESUME==='1'&&state[record.filename]){const old=state[record.filename];assert.equal(old.status,record.expected_business_decision);const run=await get('/api/workflow/status/'+old.request_id);assert.equal(run.status,'completed');console.log(record.filename,old.status,'(verified previous upload)');continue}
   await page.goto(base);await page.getByLabel('Invoice PDF',{exact:true}).setInputFiles(path.join(fixtures,'invoices',record.filename));
   const responsePromise=page.waitForResponse(r=>r.url()===base+'/api/upload'&&r.request().method()==='POST',{timeout:240000});
   await page.getByRole('button',{name:'Process invoice',exact:true}).click();
   const response=await responsePromise;assert.equal(response.status(),200,await response.text());const data=await response.json();
   assert.equal(data.status,record.expected_business_decision,record.filename);
   await page.getByTestId('decision-result').waitFor();assert((await page.getByTestId('decision-result').getByTestId('decision-badge').innerText()).toLowerCase().includes(data.status.toLowerCase().replaceAll('_',' ')));
   state[record.filename]=data;fs.writeFileSync(statePath,JSON.stringify(state,null,2));
   const run=await get('/api/workflow/status/'+data.request_id);assert.equal(run.status,'completed');assert.equal(run.stages.length,8);assert(run.stages.every(s=>['completed','skipped'].includes(s.status)),JSON.stringify(run));
   console.log(record.filename,data.status);
  }
  const first=state['inv_perfect_01.pdf'];
  const replay=await context.request.post(base+'/api/upload',{headers:{Origin:base},data:{request_id:first.request_id,filename:'inv_perfect_01.pdf',file_base64:fs.readFileSync(path.join(fixtures,'invoices/inv_perfect_01.pdf')).toString('base64')}});
  assert.equal(replay.status(),200,await replay.text());assert.equal((await replay.json()).status,'APPROVED');
  const replayAudit=await get('/api/audit/'+first.request_id);assert.equal(replayAudit.items.filter(e=>e.stage==='EXTRACT'&&e.action==='COMPLETED').length,1);assert.equal(replayAudit.items.filter(e=>e.stage==='MATCH_DECIDE'&&e.action==='COMPLETED').length,1);
  await page.screenshot({path:path.join(output,'upload-result.png'),fullPage:true});
 }
 if(mode==='replay-and-brief'){
  const id=state['inv_split_po_11c.pdf'].request_id;
  const invoiceUrl=base+'/invoice/'+id;
  await page.goto(invoiceUrl);
  const brief=page.getByRole('region',{name:'Exception Brief'});
  await brief.getByLabel('Owner').selectOption('Receiving');
  await brief.getByLabel('Due date').fill('2026-12-04');
  await brief.getByLabel('Next action').fill('Confirm the final three units received.');
  await brief.getByRole('button',{name:'Save exception brief'}).click();
  await brief.getByText('Assignment saved', {exact:false}).waitFor();
  await brief.getByRole('button',{name:'invoice number on PDF'}).click();
  await page.getByTestId('evidence-highlight').first().waitFor();
  const detail=await get('/api/invoices/'+id);
  assert.equal(detail.exception_brief.owner,'Receiving');
  assert.equal(detail.exception_brief.due_date,'2026-12-04');
  const queue=await get('/api/review-queue');
  assert.equal(queue.items.find(item=>item.request_id===id).exception_brief.version,1);
  assert((await get('/api/audit/'+id)).items.some(event=>event.stage==='EXCEPTION_BRIEF'&&event.action==='CREATED'));
  await page.getByRole('link',{name:'Decision Replay',exact:true}).click();
  await page.getByLabel('Proposed authorized amount').fill('10300');
  await page.getByRole('button',{name:'Preview decision'}).click();
  const hypothetical=page.locator('.replay-outcome').filter({has:page.getByRole('heading',{name:'Hypothetical decision'})});
  await hypothetical.getByText('quantity exceeds received',{exact:false}).waitFor();
  await page.getByLabel('Proposed ordered quantity').fill('103');
  await page.getByLabel('Proposed total received quantity').fill('103');
  await page.getByRole('button',{name:'Preview decision'}).click();
  await hypothetical.getByText('approved',{exact:true}).waitFor();
  await hypothetical.getByText('Unposted',{exact:true}).waitFor();
  assert.equal((await get('/api/invoices/'+id)).decision.status,'NEEDS_REVIEW');
  await page.screenshot({path:path.join(output,'replay-approved.png'),fullPage:true});
  const unknown=state['inv_unknown_vendor_10.pdf'].request_id;
  await page.goto(base+'/invoice/'+unknown+'/replay');
  await page.getByLabel('Vendor name',{exact:true}).fill('Acme Corporation');
  await page.getByRole('button',{name:'Preview decision'}).click();
  await page.getByRole('button',{name:'Review these corrections'}).click();
  assert.equal(await page.getByLabel('Vendor',{exact:true}).inputValue(),'Acme Corporation');
  assert.equal((await get('/api/invoices/'+unknown)).decision.status,'NEEDS_REVIEW');
 }
 if(mode==='history'){
  await page.goto(base+'/history');await page.getByText('15 submissions',{exact:false}).waitFor();assert.equal(await page.locator('tbody tr').count(),15);
  await page.getByLabel('Filter decision').selectOption('REJECTED_DUPLICATE');await page.waitForFunction(()=>document.querySelectorAll('tbody tr').length===4);
  assert.equal((await get('/api/invoices?status=REJECTED_DUPLICATE')).total,4);
  await page.getByLabel('Filter decision').selectOption('');await page.getByLabel('Search invoice number').fill('011C');await page.waitForFunction(()=>document.querySelectorAll('tbody tr').length===1);
  await page.getByLabel('Search invoice number').fill('');await page.waitForFunction(()=>document.querySelectorAll('tbody tr').length===15);
  await page.getByRole('button',{name:'Amount',exact:true}).click();await page.screenshot({path:path.join(output,'history.png'),fullPage:true});
 }
 if(mode==='detail'){
  const id=state['inv_perfect_01.pdf'].request_id;await page.goto(base+'/invoice/'+id);await page.getByRole('heading',{name:'Extracted fields'}).waitFor();
  const invoice=await get('/api/invoices/'+id);await page.getByRole('button',{name:invoice.fields.invoice_number,exact:true}).click();await page.getByTestId('evidence-highlight').first().waitFor({timeout:30000});
  assert(await page.locator('canvas').evaluate(c=>c.width>0));await page.getByText('Full extraction JSON',{exact:true}).click();await page.getByRole('heading',{name:'Audit trail'}).waitFor();
  assert((await get('/api/audit/'+id)).items.length>=10);await page.screenshot({path:path.join(output,'detail.png'),fullPage:true});
 }
 if(mode==='review'){
  const id=state['inv_unknown_vendor_10.pdf'].request_id;const existing=await get('/api/invoices/'+id);
  if(process.env.DASHBOARD_RESUME==='1'&&existing.decision?.status==='APPROVED'){assert.equal(existing.fields.vendor_name,'Acme Corporation');assert.equal(existing.decision.revision,2);assert((await get('/api/audit/'+id)).items.some(e=>e.stage==='REVALIDATE'));console.log('Verified previously completed browser review');}else{await page.goto(base+'/review?id='+id);await page.getByLabel('Vendor',{exact:true}).fill('Acme Corporation');
  await page.getByLabel('Invoice number',{exact:true}).focus();await page.getByTestId('evidence-highlight').first().waitFor({timeout:30000});
  await page.getByLabel('Review comment').fill('Verified vendor against source invoice.');
  const responsePromise=page.waitForResponse(r=>r.url()===base+'/api/review'&&r.request().method()==='POST',{timeout:60000});await page.getByRole('button',{name:'Approve after checks',exact:true}).click();
  const response=await responsePromise;assert.equal(response.status(),200,await response.text());const decision=await response.json();assert.equal(decision.status,'APPROVED');assert.equal(decision.revision,2);
  await page.getByTestId('decision-result').getByTestId('decision-badge').waitFor();assert(!(await get('/api/review-queue')).items.some(r=>r.request_id===id));
  await page.screenshot({path:path.join(output,'review-resolved.png'),fullPage:true});}
 }
 if(mode==='review-actions'){
  const id=state['inv_split_po_11c.pdf'].request_id;await page.goto(base+'/review?id='+id);await page.getByLabel('Review comment').fill('Please confirm receipt quantities.');
  let responsePromise=page.waitForResponse(r=>r.url()===base+'/api/review'&&r.request().method()==='POST');await page.getByRole('button',{name:'Request clarification',exact:true}).click();
  let response=await responsePromise;assert.equal(response.status(),200,await response.text());assert.equal((await response.json()).status,'NEEDS_REVIEW');
  await page.getByRole('button',{name:'Continue reviewing latest revision'}).click();await page.getByLabel('Review comment').fill('Receipt mismatch confirmed; reject this test invoice.');
  responsePromise=page.waitForResponse(r=>r.url()===base+'/api/review'&&r.request().method()==='POST');await page.getByRole('button',{name:'Reject',exact:true}).click();
  response=await responsePromise;assert.equal(response.status(),200,await response.text());assert.equal((await response.json()).status,'REJECTED');
 }
 if(mode==='analytics'){
  const d=await get('/api/stats');assert.equal(d.total_processed,15);assert.equal(d.duplicate_count,4);assert.equal(d.auto_approval_rate,8/15);assert.equal(d.review_rate,2/15);assert.equal(d.ai_cost_per_invoice,null);assert(d.avg_processing_ms>0);
  await page.goto(base);await page.getByTestId('analytics').getByText('15',{exact:true}).waitFor();await page.screenshot({path:path.join(output,'upload.png'),fullPage:true});
  const unauth=await request.newContext({timeout:15000});assert.equal((await unauth.get(base+'/api/stats')).status(),401);await unauth.dispose();
  const badOrigin=await context.request.post(base+'/api/review',{headers:{Origin:'https://untrusted.example'},data:{}});assert.equal(badOrigin.status(),403);
  const body=await (await context.request.get(base)).text();assert(!body.includes(process.env.WORKFLOW_API_TOKEN||'__NO_TOKEN__'));
  const html=await page.content();const scriptPaths=[...html.matchAll(/src="([^\"]+\.js[^\"]*)"/g)].map(m=>m[1]);for(const s of scriptPaths){const text=await (await context.request.get(new URL(s,base).href)).text();assert(!text.includes(process.env.WORKFLOW_API_TOKEN||'__NO_TOKEN__'))}
 }
 if(mode==='mobile'){
  await page.setViewportSize({width:390,height:844});
  for(const route of ['/','/history','/review?id='+state['inv_split_po_11c.pdf'].request_id]){await page.goto(base+route);await page.getByRole('heading',{level:1}).waitFor();if(route.includes('review')){await page.getByLabel('Vendor',{exact:true}).waitFor();await page.locator('canvas').waitFor()}
   assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),route+' overflows viewport');
   await page.screenshot({path:path.join(output,route==='/'?'mobile-upload.png':route.includes('history')?'mobile-history.png':'mobile-review.png'),fullPage:true});
  }
 }
 if(mode==='batch-retry'){
  const files=JSON.parse(fs.readFileSync(path.join(fixtures,'manifest.json'))).slice(0,10);
  const attempts=new Map();
  let active=0, peak=0;
  const failOnce=files[0].filename;
  await page.route('**/api/upload', async route=>{
   const body=route.request().postDataJSON(), ids=attempts.get(body.filename)||[];
   ids.push(body.request_id);
   attempts.set(body.filename,ids);
   if(body.filename===failOnce && ids.length===1) {
    await route.abort('connectionreset');
    return;
   }
   active++;
   peak=Math.max(peak,active);
   try {const response=await route.fetch({timeout:240000});await route.fulfill({response});}
   finally {active--;}
  });
  await page.goto(base);
  // A legal trailing PDF comment makes the scan and digital PDFs exercise fresh extraction.
  await page.getByLabel('Invoice PDF',{exact:true}).setInputFiles(files.map(file=>({
   name:file.filename, mimeType:'application/pdf',
   buffer:Buffer.concat([fs.readFileSync(path.join(fixtures,'invoices',file.filename)),Buffer.from('\n% batch transport test\n')]),
  })));
  await page.getByRole('button',{name:'Process 10 invoices',exact:true}).click();
  await page.getByRole('button',{name:'Batch finished with errors'}).waitFor({timeout:300000});
  const detail=page.getByRole('link',{name:'View detail',exact:true});
  assert.equal(await detail.count(),9);
  await page.getByRole('button',{name:'Retry this file'}).click();
  await page.getByRole('button',{name:'Decision received',exact:true}).waitFor({timeout:240000});
  assert.equal(await detail.count(),10);
  assert.equal(attempts.size,10);
  assert.equal(new Set(await detail.evaluateAll(links=>links.map(link=>link.href))).size,10);
  assert(peak>1 && peak<=3,'Concurrent uploads: '+peak);
  for(const [name,ids] of attempts){
   assert.equal(ids.length,name===failOnce?2:1,name);
   assert.equal(new Set(ids).size,1,'Retry must keep the original invoice request ID');
  }
  const expected=errors.findIndex(message=>message.includes('ERR_CONNECTION_RESET'));
  if(expected>=0) errors.splice(expected,1);
 }
 assert.deepEqual(errors,[],'Browser JavaScript errors');const closeTimer=setTimeout(()=>{console.error('Browser shutdown timed out');process.exit(1)},30000);closeTimer.unref();await browser.close();clearTimeout(closeTimer);console.log('PASS',mode);
})().catch(e=>{console.error(e);process.exit(1)});
