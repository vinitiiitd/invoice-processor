import {NextRequest,NextResponse} from 'next/server';
import {z} from 'zod';
import {backend,webhook,credentials} from '@/lib/server';
import {readJsonBody,BodyError} from '@/lib/request-body.mjs';
export const runtime='nodejs';export const dynamic='force-dynamic';
const uuid=z.string().uuid();
async function proxy(req:NextRequest,{params}:{params:Promise<{path:string[]}>}){
 const parts=(await params).path, path=parts.join('/');
 if(path==='health')return NextResponse.json({status:'ok'});
 try{
  let target='',review=false,body:string|undefined;
  if(req.method==='GET'){
   if(path==='invoices'||path==='stats'||path==='purchase-orders'||path==='vendors')target='/dashboard/'+path+req.nextUrl.search;
   else if(parts[0]==='invoices'&&parts.length===2){uuid.parse(parts[1]);target='/dashboard/invoices/'+parts[1]}
   else if(parts[0]==='audit'&&parts.length===2){uuid.parse(parts[1]);target='/workflow/audit/'+parts[1]}
   else if(parts[0]==='workflow'&&parts[1]==='status'&&parts.length===3){uuid.parse(parts[2]);target='/workflow/status/'+parts[2]}
   else if(path==='review-queue'){target='/review-queue';review=true}
   else if(['review','pdf','page'].includes(parts[0])&&parts.length>1){uuid.parse(parts[1]);review=true;
    if(parts[0]==='review'&&parts.length===2)target='/review-data/'+parts[1];
    if(parts[0]==='pdf'&&parts.length===2)target='/review-pdf/'+parts[1];
    if(parts[0]==='page'&&parts.length===3&&/^\d{1,3}$/.test(parts[2]))target='/review-page/'+parts[1]+'/'+parts[2];
   }
  }else{
   const origin=req.headers.get('origin');
   const host=(req.headers.get('x-forwarded-host')||req.headers.get('host')||'').split(',')[0].trim();
   const proto=(req.headers.get('x-forwarded-proto')||'').split(',')[0].trim()||(req.url.startsWith('https://')?'https':'http');
   const allowed=new Set(host?[`${proto}://${host}`,`https://${host}`]:[]);
   if(!origin||!allowed.has(origin))return NextResponse.json({error:{message:'Same-origin submission required.'}},{status:403});
   if(Number(req.headers.get('content-length')||0)>30*1024*1024)return NextResponse.json({error:{message:'Upload exceeds 20 MB PDF limit.'}},{status:413});
   const input=await readJsonBody(req);
   if(path==='upload'){const parsed=z.object({request_id:uuid,file_base64:z.string().min(1).max(28*1024*1024),filename:z.string().max(255).refine(v=>/\.pdf$/i.test(v)&&!/[\\/]/.test(v))}).strict().parse(input);if(Buffer.byteLength(parsed.file_base64,'base64')>20*1024*1024)return NextResponse.json({error:{message:'PDF exceeds 20 MB.'}},{status:413});body=JSON.stringify(parsed);target=webhook()+'/invoice-upload'}
   if(path==='review'){const parsed=z.object({request_id:uuid,invoice_id:uuid.nullable(),expected_revision:z.number().int().positive(),corrections:z.record(z.string(),z.unknown()),comment:z.string().max(2000),action:z.enum(['approve','reject','request_clarification']),review_id:uuid,review_token:z.string().min(1).max(2048)}).strict().parse(input);body=JSON.stringify(parsed);target=webhook()+'/invoice-review'}
   if(path==='replay'){body=JSON.stringify(input);target='/replay'}
   if(path==='purchase-orders/import'){body=JSON.stringify(input);target='/dashboard/purchase-orders/import'}
   if(path==='vendors/approve'){body=JSON.stringify(input);target='/dashboard/vendors/approve'}
   if(parts[0]==='invoices'&&parts.length===3&&parts[2]==='exception-brief'){
    uuid.parse(parts[1]);body=JSON.stringify(input);target='/dashboard/invoices/'+parts[1]+'/exception-brief';
   }
  }
  if(!target)return NextResponse.json({error:{message:'Route not found.'}},{status:404});
  const response=await fetch(target.startsWith('http')?target:backend()+target,{method:req.method,headers:{...credentials(review),'Content-Type':'application/json'},body,cache:'no-store',signal:AbortSignal.timeout(180000)});
  const headers={'Content-Type':response.headers.get('content-type')||'application/json','Cache-Control':'no-store',...(response.headers.has('retry-after')?{'Retry-After':response.headers.get('retry-after')!}:{})};
  if(path.startsWith('pdf/')||path.startsWith('page/'))return new NextResponse(response.body,{status:response.status,headers});
  const raw=await response.text();
  let result:Record<string,unknown>;
  try{result=JSON.parse(raw) as Record<string,unknown>;}catch(parseErr){console.error('[bff] non-JSON',req.method,path,response.status,raw.slice(0,300));throw parseErr;}
  if(parts[0]==='review'&&req.method==='GET'){delete result.review_webhook_url;result.pdf_url=result.pdf_url?'/api/pdf/'+parts[1]:null}
  return NextResponse.json(result,{status:response.status,headers});
 }catch(error){
  console.error('[bff]',req.method,path,error);
  if(error instanceof BodyError)return NextResponse.json({error:{message:error.message}},{status:error.status});
  if(error instanceof z.ZodError)return NextResponse.json({error:{message:'Invalid request.',details:error.flatten()}},{status:422});
  return NextResponse.json({error:{message:error instanceof Error&&error.message.includes('not configured')?error.message:'The processing service is unavailable. Retry with the same request ID.'}},{status:502});
 }
}
export const GET=proxy;export const POST=proxy;
