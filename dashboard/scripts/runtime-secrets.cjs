'use strict';
// Read mounted secrets before Next.js creates its server and middleware contexts.
const fs=require('node:fs'),path=require('node:path');
for(const name of ['WORKFLOW_API_TOKEN','REVIEW_PASSWORD','DASHBOARD_PASSWORD']){
 const location=process.env[name+'_FILE'];
 if(location){const value=fs.readFileSync(location,'utf8').replace(/[\r\n]+$/,'');if(!value)throw Error(name+' secret file is empty');process.env[name]=value;}
}
if(!process.argv[2])throw Error('Pass the Next.js standalone server path');
require(path.resolve(process.argv[2]));
