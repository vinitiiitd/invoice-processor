const {test}=require('node:test'),assert=require('node:assert/strict');
const lib=()=>import('../src/lib/request-body.mjs');
test('accepts bounded JSON',async()=>{const {readJsonBody}=await lib();assert.deepEqual(await readJsonBody(new Request('http://local',{method:'POST',body:'{"ok":true}'}),50),{ok:true});});
test('rejects declared oversized body before parsing',async()=>{const {readJsonBody}=await lib();await assert.rejects(()=>readJsonBody(new Request('http://local',{method:'POST',headers:{'Content-Length':'999'},body:'{}'}),8),{status:413});});
test('rejects a chunked body that exceeds its actual limit',async()=>{const {readJsonBody}=await lib();const stream=new ReadableStream({start(c){c.enqueue(new Uint8Array(8));c.enqueue(new Uint8Array(8));c.close();}});const req=new Request('http://local',{method:'POST',body:stream,duplex:'half'});await assert.rejects(()=>readJsonBody(req,10),{status:413});});
test('rejects malformed JSON and invalid encoding with 400',async()=>{const {readJsonBody}=await lib();for(const body of ['{',new Uint8Array([255])])await assert.rejects(()=>readJsonBody(new Request('http://local',{method:'POST',body})),{status:400});});
