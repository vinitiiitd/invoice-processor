'use strict';
const fs = require('node:fs');
const token = process.env.WORKFLOW_API_TOKEN;
if (!token || token.length < 24) throw new Error('WORKFLOW_API_TOKEN must contain at least 24 characters');
const output = process.argv[2];
if (!output) throw new Error('Pass a private temporary output path');
fs.writeFileSync(output, JSON.stringify([{
  id:'invoiceWorkflowApi',name:'Invoice Workflow API',type:'httpHeaderAuth',
  data:{name:'X-Workflow-Token',value:token}
}]), {mode:0o600});
