import {NextResponse,type NextRequest} from 'next/server';
function equal(a:string,b:string){let difference=a.length^b.length;for(let i=0;i<Math.max(a.length,b.length);i++)difference|=(a.charCodeAt(i)||0)^(b.charCodeAt(i)||0);return difference===0}
export function middleware(req:NextRequest){
 if(req.nextUrl.pathname==='/api/health')return NextResponse.next();
 const password=process.env.DASHBOARD_PASSWORD||process.env.REVIEW_PASSWORD;
 let user='reviewer',valid=false;
 try{const [scheme,encoded]= (req.headers.get('authorization')||'').split(' ');const decoded=atob(encoded||'');const split=decoded.indexOf(':');user=decoded.slice(0,split);valid=scheme?.toLowerCase()==='basic'&&equal(user,process.env.REVIEW_USERNAME||'reviewer')&&!!password&&equal(decoded.slice(split+1),password)}catch{}
 if(!valid)return new NextResponse(password?'Sign in with your reviewer credentials.':'Set REVIEW_PASSWORD or DASHBOARD_PASSWORD on the server.',{status:password?401:503,headers:{'WWW-Authenticate':'Basic realm="Invoice workspace", charset="UTF-8"','Cache-Control':'no-store'}});
 const headers=new Headers(req.headers);headers.set('x-dashboard-user',user);
 return NextResponse.next({request:{headers}});
}
export const config={matcher:['/((?!_next/static|_next/image|favicon.ico|pdf.worker.min.mjs).*)']};
