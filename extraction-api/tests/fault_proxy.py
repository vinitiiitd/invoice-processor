"""Local integration-test proxy. Never copied into the production image.

FAULT_EXTRACT_FAILURES=2 injects two 503s before forwarding real /extract requests,
so the imported n8n workflow executes its actual 5s/15s Wait nodes.
"""
import os
import httpx
from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.responses import JSONResponse, Response

app = FastAPI()
remaining = int(os.getenv('FAULT_EXTRACT_FAILURES','0'))
processing = int(os.getenv('FAULT_PROCESSING_RESPONSES','0'))


@app.api_route('/{path:path}',methods=['GET','POST','OPTIONS'])
async def forward(path: str,request: Request,background: BackgroundTasks):
    global remaining,processing
    if path=='extract' and request.method=='POST' and remaining>0:
        remaining -= 1
        return JSONResponse(status_code=503,content={'error':{'code':'INJECTED_TRANSIENT_FAILURE',
            'message':'Deliberate test-only transient failure'}})
    headers = {key:value for key,value in request.headers.items() if key.lower() not in {'host','content-length'}}
    headers['accept-encoding'] = 'identity'
    data = await request.body()
    if path=='extract' and request.method=='POST' and processing>0:
        processing -= 1
        async def complete_extraction():
            async with httpx.AsyncClient(timeout=180) as client:
                response = await client.post(os.getenv('FAULT_PROXY_TARGET','http://127.0.0.1:18000')+'/extract',
                    content=data,headers=headers)
                response.raise_for_status()
        background.add_task(complete_extraction)
        return JSONResponse(status_code=202,headers={'Retry-After':'3'},
            content={'kind':'processing','error':{'code':'REQUEST_PROCESSING'}})
    async with httpx.AsyncClient(timeout=180) as client:
        response = await client.request(request.method,os.getenv('FAULT_PROXY_TARGET','http://127.0.0.1:18000')+'/'+path,
            params=request.query_params,content=data,headers=headers)
    return Response(response.content,status_code=response.status_code,headers={
        key:value for key,value in response.headers.items() if key.lower() not in
        {'content-length','transfer-encoding','content-encoding','connection'}})
