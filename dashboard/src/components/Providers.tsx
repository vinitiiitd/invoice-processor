'use client';
import {QueryClient,QueryClientProvider} from '@tanstack/react-query';
import {createContext,useContext,useState} from 'react';
const Auth=createContext({user:'reviewer'});
export const useAuth=()=>useContext(Auth);
export default function Providers({children,user}:{children:React.ReactNode;user:string}){const [client]=useState(()=>new QueryClient({defaultOptions:{queries:{retry:1,staleTime:5000,refetchOnWindowFocus:false}}}));return <Auth.Provider value={{user}}><QueryClientProvider client={client}>{children}</QueryClientProvider></Auth.Provider>}
