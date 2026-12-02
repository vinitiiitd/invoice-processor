import {fileURLToPath} from 'node:url';
export default {output:'standalone',outputFileTracingRoot:fileURLToPath(new URL('.',import.meta.url)),poweredByHeader:false,experimental:{cpus:1,middlewareClientMaxBodySize:'30mb'},webpack:(config)=>{config.resolve.alias.canvas=false;return config;}};
