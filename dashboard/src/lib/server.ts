import 'server-only';
export function backend(){return (process.env.WORKFLOW_API_URL||'http://localhost:8000').replace(/\/$/,'')}
export function webhook(){return (process.env.N8N_WEBHOOK_URL||'http://localhost:5678/webhook').replace(/\/$/,'')}
export function credentials(review=false){
 const token=process.env.WORKFLOW_API_TOKEN;
 if(!token)throw new Error('WORKFLOW_API_TOKEN is not configured on the dashboard server.');
 return {'X-Workflow-Token':token,...(review?{Authorization:'Basic '+Buffer.from(`${process.env.REVIEW_USERNAME||'reviewer'}:${process.env.REVIEW_PASSWORD||''}`).toString('base64')}:{})};
}
