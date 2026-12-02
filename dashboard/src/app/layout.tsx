import type {Metadata} from 'next';import {headers} from 'next/headers';import Providers from '@/components/Providers';import Navigation from '@/components/Navigation';import './globals.css';
export const metadata:Metadata={title:'Ledger / flow — Invoice workspace',description:'Invoice processing, review, and a complete decision trail.',icons:{icon:'/favicon.svg'}};
export const dynamic='force-dynamic';
export default async function RootLayout({children}:{children:React.ReactNode}){return <html lang="en"><body><Providers user={(await headers()).get('x-dashboard-user')||'reviewer'}><Navigation/><main id="main-content">{children}</main></Providers></body></html>}
