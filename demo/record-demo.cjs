// Real application interaction; no mocked requests or altered decisions.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {spawn}=require('node:child_process');
const {once}=require('node:events');
const {chromium}=require('../dashboard/node_modules/playwright');
const root=path.resolve(__dirname,'..'),run=process.env.DEMO_RUN||'run1';
const capture=process.argv.includes('--capture'),base=process.env.DASHBOARD_URL||'http://127.0.0.1:3001';
const out=path.join(root,'tmp/day7',run);fs.mkdirSync(out,{recursive:true});
// Read the local private environment without ever printing it or placing it in video.
const env=Object.fromEntries(fs.readFileSync(path.join(root,'.env'),'utf8').split('\n').filter(x=>x.includes('=')).map(x=>{const i=x.indexOf('=');return[x.slice(0,i),x.slice(i+1)]}));
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH||'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'});
 let encoder,recording=false,frames,encoderError='';
 const context=await browser.newContext({httpCredentials:{username:'reviewer',password:env.REVIEW_PASSWORD},viewport:{width:1440,height:1000}});
 const page=await context.newPage();page.setDefaultTimeout(30000);
 const get=async p=>{const r=await context.request.get(base+p);assert.equal(r.status(),200);return r.json()};
 const initial=await get('/api/invoices');assert.equal(initial.total,0,'Demo requires a fresh isolated deployment');
 let started=Date.now();
 const results={run,started_at:new Date().toISOString(),capture,automated:true,checks:[]};
 const at=async sec=>{if(capture)await sleep(Math.max(0,started+sec*1000-Date.now()))};
 const card=async(title,body)=>{await page.setContent(`<html><body style="margin:0;background:#111827;color:#f8fafc;font:28px -apple-system,BlinkMacSystemFont,sans-serif;display:flex;align-items:center;height:100vh"><main style="padding:90px;max-width:1100px"><p style="color:#93c5fd;font-size:22px">PS-1 · INVOICE PROCESSING</p><h1 style="font-size:58px">${title}</h1><p style="line-height:1.65">${body}</p><p style="font-size:20px;color:#94a3b8">Real local workflow · Synthesized narration · Fixture data only</p></main></body></html>`)};
 const upload=async(name,expected)=>{
  await page.goto(base);await page.getByLabel('Invoice PDF',{exact:true}).setInputFiles(path.join(root,'extraction-api/test_fixtures/invoices',name));
  const responsePromise=page.waitForResponse(r=>r.url()===base+'/api/upload'&&r.request().method()==='POST',{timeout:240000});
  await page.getByRole('button',{name:'Process invoice',exact:true}).click();const response=await responsePromise;
  assert.equal(response.status(),200);const data=await response.json();assert.equal(data.status,expected,name);
  await page.getByTestId('decision-result').waitFor();
  const status=await get('/api/workflow/status/'+data.request_id);assert.equal(status.status,'completed');assert.equal(status.stages.length,8);
  results.checks.push({filename:name,status:data.status,request_id:data.request_id,stages:status.stages.length});
  console.log(name,data.status);return data;
 };
 const detail=async d=>{await page.goto(base+'/invoice/'+d.request_id);await page.getByRole('heading',{name:'Extracted fields'}).waitFor();const data=await get('/api/invoices/'+d.request_id);await page.getByRole('button',{name:data.fields.invoice_number,exact:true}).click();await page.getByTestId('evidence-highlight').first().waitFor();return data};
 try{
  await card('Readable is not the same as payable.','Extract fields → validate policy → match purchase orders → decide → review with evidence.<br>n8n + FastAPI + PostgreSQL + Next.js');
  if(capture){
   encoder=spawn('ffmpeg',['-hide_banner','-loglevel','error','-y','-f','image2pipe','-framerate','2','-vcodec','mjpeg','-i','pipe:0','-an','-c:v','libx264','-preset','veryfast','-crf','22','-pix_fmt','yuv420p',path.join(out,'browser.mp4')],{stdio:['pipe','ignore','pipe']});
   encoder.stderr.on('data',d=>encoderError+=d);encoder.stdin.on('error',()=>{});recording=true;
   frames=(async()=>{let n=0;const began=Date.now();while(recording){const bytes=await page.screenshot({type:'jpeg',quality:85});if(!encoder.stdin.write(bytes))await once(encoder.stdin,'drain');n++;await sleep(Math.max(0,began+n*500-Date.now()))}return n})();
  }
  started=Date.now();
  await at(30);
  const happy=await upload('inv_perfect_01.pdf','APPROVED');
  await page.getByRole('heading',{name:'From document to decision'}).scrollIntoViewIfNeeded();await at(48);
  await page.getByTestId('decision-result').scrollIntoViewIfNeeded();await at(58);
  await detail(happy);await at(75);await page.getByRole('heading',{name:'Audit trail'}).scrollIntoViewIfNeeded();
  await at(90);
  await upload('inv_split_po_11a.pdf','APPROVED');await at(102);
  await upload('inv_split_po_11b.pdf','APPROVED');await at(114);
  const split=await upload('inv_split_po_11c.pdf','NEEDS_REVIEW');
  const splitData=await get('/api/invoices/'+split.request_id);
  assert(splitData.decision.allocations.some(a=>Number(a.deviation_pct)===3&&!a.posted),'3% proposal must remain unposted');
  results.split_allocations=splitData.decision.allocations;
  await page.getByTestId('decision-result').scrollIntoViewIfNeeded();await at(135);
  await detail(split);await page.getByTestId('decision-result').scrollIntoViewIfNeeded();
  await at(150);
  const scan=await upload('inv_scanned_noisy_08.pdf','APPROVED');
  const scanned=await detail(scan);assert(scanned.extraction.extraction_method.includes('tesseract'));
  results.scan={method:scanned.extraction.extraction_method,fallback_status:scanned.extraction.fallback_status,llm_calls:scanned.extraction.llm_calls};
  await at(180);await page.getByText('Full extraction JSON',{exact:true}).click();await page.getByText('Full extraction JSON',{exact:true}).scrollIntoViewIfNeeded();
  await at(210);await page.goto(base+'/history');await page.getByRole('heading',{level:1}).waitFor();await at(224);
  await page.goto(base);await page.getByTestId('analytics').waitFor();
  results.analytics=await get('/api/stats');assert.equal(results.analytics.total_processed,5);
  await at(240);await card('Next: validate beyond the fixture set.','15/15 fixture decisions · 141 backend + 5 dashboard + 9 full-stack checks.<br><br>Larger real corpus · paid-model measurement · SSO/RBAC · queued OCR workers.<br><br>Public hosting and coordinator delivery still require external account setup.');
  await at(270);await page.screenshot({path:path.join(out,'closing.png')});
  results.elapsed_seconds=(Date.now()-started)/1000;results.passed=true;
  fs.writeFileSync(path.join(out,'results.json'),JSON.stringify(results,null,2));
 }finally{
  recording=false;if(frames)await frames;
  if(encoder){encoder.stdin.end();const [code]=await once(encoder,'close');assert.equal(code,0,encoderError)}
  await browser.close();
 }
 console.log('PASS',run,capture?'recorded':'automated rehearsal');
})().catch(e=>{console.error(e.message);process.exit(1)});
