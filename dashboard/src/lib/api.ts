import type {Invoice,InvoiceList,Stats,Audit,RunStatus,ReviewData,ReviewSubmission,Decision,Fields,ReplayScenario,ReplayResult,ExceptionBrief,PurchaseOrderItem,AllowlistedVendor,POImportResult} from './types';
export class ApiError extends Error {constructor(message:string,public status:number,public body:unknown){super(message)}}
export async function api<T>(path:string,options:RequestInit={}):Promise<T>{
 const response=await fetch('/api/'+path,{...options,headers:{'Content-Type':'application/json',...options.headers}});
 const body=await response.json();
 if(!response.ok)throw new ApiError(body.error?.message||body.detail||`Request failed (${response.status})`,response.status,body);
 return body as T;
}
export const uploadInvoice=(payload:{request_id:string;file_base64:string;filename:string})=>api<Decision>('upload',{method:'POST',body:JSON.stringify(payload)});
export const getInvoice=(id:string)=>api<Invoice>('invoices/'+id);
export const getInvoices=(filters:Record<string,string>)=>api<InvoiceList>('invoices?'+new URLSearchParams(filters));
export const getAudit=(id:string)=>api<{items:Audit[]}>('audit/'+id);
export const getReviewQueue=()=>api<{items:{request_id:string;decision:Decision;fields:Fields;exception_brief?:ExceptionBrief|null}[]}>('review-queue');
export const getReview=(id:string)=>api<ReviewData>('review/'+id);
export const submitReview=(payload:ReviewSubmission)=>api<Decision>('review',{method:'POST',body:JSON.stringify(payload)});
export const getStats=()=>api<Stats>('stats');
export const getPurchaseOrders=()=>api<{items:PurchaseOrderItem[]}>('purchase-orders');
export const importPurchaseOrders=(csvText:string)=>api<POImportResult>('purchase-orders/import',{method:'POST',body:JSON.stringify({csv_text:csvText})});
export const approveVendor=(payload:{request_id?:string;expense_terms?:string[];vendor_name:string;po_mandatory?:boolean;expense_category?:string;max_non_po_amount?:string})=>api<{vendor:AllowlistedVendor;already_exists:boolean}>('vendors/approve',{method:'POST',body:JSON.stringify(payload)});
export const getVendors=()=>api<{items:AllowlistedVendor[]}>('vendors');
export const getRunStatus=(id:string)=>api<RunStatus>('workflow/status/'+id);
export const replayDecision=(scenario:ReplayScenario)=>api<ReplayResult>('replay',{method:'POST',body:JSON.stringify(scenario)});
export const saveExceptionBrief=(id:string, brief:Pick<ExceptionBrief,'owner'|'next_action'|'due_date'> & {expected_revision:number;expected_version:number})=>
  api<ExceptionBrief>('invoices/'+id+'/exception-brief',{method:'POST',body:JSON.stringify(brief)});
export function money(value:unknown,currency='USD'){if(value===null||value===undefined||value==='')return '—';const n=Number(value);if(!Number.isFinite(n))return '—';try{return new Intl.NumberFormat('en-US',{style:'currency',currency}).format(n)}catch{return `${currency} ${n.toFixed(2)}`}}
export function label(value:string){return value.toLowerCase().replaceAll('_',' ')}
