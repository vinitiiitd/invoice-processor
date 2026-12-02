export type DecisionStatus='APPROVED'|'APPROVED_WITH_NOTES'|'NEEDS_REVIEW'|'REJECTED'|'REJECTED_DUPLICATE';
export interface Fields {vendor_tax_id?:string|null;bank_account?:string|null;tax_mode?:'separated'|'embedded'|null;vendor_name:string|null;customer_name?:string|null;invoice_number:string|null;invoice_date:string|null;due_date?:string|null;currency:string|null;subtotal:string|null;tax:string|null;discount?:string|null;shipping?:string|null;total:string|null;po_references:string[];line_items:LineItem[]}
export interface LineItem {description:string;quantity:string|null;unit_price:string|null;line_total:string|null;po_number:string|null;po_line_num:number|null}
export interface Evidence {page:number;bbox:[number,number,number,number];page_size:[number,number];source_text:string;source:string}
export interface Extraction {fields:Fields;extraction_confidence:number;extraction_method:string;processing_time_ms:number;source_evidence:Record<string,Evidence[]>;validation:{passed:boolean;issues:{code:string;field:string;message:string}[]};warnings:string[]}
export interface Decision {status:DecisionStatus;request_id:string;invoice_id:string|null;revision:number;reasoning:Record<string,unknown>[];conflicts:Record<string,unknown>[];allocations:{po_number:string;amount:string;deviation_pct:string;tier:string;posted:boolean;line_quantities:unknown[]}[]}
export interface ReplayScenario {
  request_id: string;
  expected_revision: number;
  corrections?: Partial<Fields>;
  po_number?: string;
  po_authorized_amount?: string;
  receipt_line_num?: number;
  receipt_quantity?: string;
  ordered_quantity?: string;
}
export interface ReplayResult {recorded: Decision; preview: Decision; expires_at: string}
export interface ExceptionBrief {
  revision: number;
  version: number;
  owner: 'AP' | 'Receiving' | 'Buyer';
  next_action: string;
  due_date: string | null;
}
export interface Invoice {request_id:string;invoice_id:string|null;created_at:string;updated_at:string;status:string;fields:Partial<Fields>;decision:Decision|null;extraction?:Extraction;original_decision?:Decision;error?:unknown;exception_brief?:ExceptionBrief|null}
export interface InvoiceList {items:Invoice[];total:number;page:number;page_size:number}
export interface Stats {total_processed:number;auto_approval_rate:number;review_rate:number;duplicate_count:number;duplicate_prevented:Record<string,string>;avg_processing_ms:number|null;ai_cost_per_invoice:number|null;ai_cost_note:string;rate_basis:string;timing_basis:string}
export interface Audit {id:string;stage:string;action:string;before_json:unknown;after_json:unknown;user_id:string;created_at:string}
export interface RunStage {name:string;status:string;duration_ms:number|null;events:unknown[]}
export interface RunStatus {request_id:string;status:string;decision:Decision|null;error?:unknown;stages:RunStage[];timing_basis:string}
export interface ReviewData {request_id:string;decision:Decision;extraction:Extraction;pages:{width:number;height:number}[];review_token:string;pdf_url:string|null;exception_brief?:ExceptionBrief|null}
export interface ReviewSubmission {request_id:string;invoice_id:string|null;expected_revision:number;corrections:Partial<Fields>;comment:string;action:'approve'|'reject'|'request_clarification';review_id:string;review_token:string}
export interface POLineItemView {line_num:number;description:string;qty_ordered:string;unit_price:string;qty_received:string;qty_invoiced:string}
export interface POReceiptView {gr_number:string;received_date:string;line_items:{line_num:number;qty_received:string;notes?:string}[]}
export interface POAllocationView {request_id:string;invoice_id:string;invoice_number:string;invoice_status:string;amount:string;line_quantities:unknown[]}
export interface PurchaseOrderItem {
  id:string;po_number:string;vendor_id:string;vendor_name:string;currency:string;status:string;
  amount_authorized:string;amount_invoiced_to_date:string;remaining_amount:string;utilization_pct:number;tolerance_pct:string;
  line_items:POLineItemView[];receipts:POReceiptView[];allocations:POAllocationView[];
}
export interface AllowlistedVendor {vendor_id:string;vendor_name:string;status?:string;po_mandatory?:boolean;expense_category?:string;max_non_po_amount?:string;aliases?:string[]}
export interface POImportResult {imported_pos:string[];skipped_pos:string[];reprocessed:{request_id:string;previous_status:string;new_status:string}[]}
