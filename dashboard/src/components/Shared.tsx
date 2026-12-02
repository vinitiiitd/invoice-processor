'use client';
import {Check,Clock3,Copy,AlertCircle,X,FileText} from 'lucide-react';import {label} from '@/lib/api';
export function Badge({status}:{status:string}){const Icon=status.startsWith('APPROVED')?Check:status==='NEEDS_REVIEW'?Clock3:status==='REJECTED_DUPLICATE'?Copy:status==='REJECTED'?X:Clock3;return <span className={'badge '+status.toLowerCase()} data-testid="decision-badge"><Icon size={13}/>{label(status)}</span>}
export function ErrorBox({error}:{error:unknown}){return <div className="error-box" role="alert"><AlertCircle size={18}/><span>{error instanceof Error?error.message:String(error)}</span></div>}
export function Loading(){return <div className="loading" role="status"><span className="spinner"/> Loading workspace data…</div>}
export function Empty({title,children}:{title:string;children:React.ReactNode}){return <div className="empty"><FileText size={30}/><h3>{title}</h3><p>{children}</p></div>}
export function JsonBlock({value}:{value:unknown}){return <pre className="json">{JSON.stringify(value,null,2)}</pre>}
