export class BodyError extends Error {
  constructor(message,status){super(message);this.status=status;}
}
export async function readJsonBody(request,maxBytes=30*1024*1024){
  if(Number(request.headers.get('content-length')||0)>maxBytes)throw new BodyError('Request exceeds the upload size limit.',413);
  if(!request.body)throw new BodyError('JSON body required.',400);
  const reader=request.body.getReader(),chunks=[];let size=0;
  try{
    while(true){const {done,value}=await reader.read();if(done)break;size+=value.byteLength;
      if(size>maxBytes){await reader.cancel();throw new BodyError('Request exceeds the upload size limit.',413);}
      chunks.push(Buffer.from(value));
    }
    try{return JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(Buffer.concat(chunks,size)));}
    catch{throw new BodyError('Valid UTF-8 JSON required.',400);}
  }finally{reader.releaseLock();}
}
