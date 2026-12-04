import {defineConfig} from "@playwright/test";
const port = process.env.PW_PORT ?? "3000";
const baseURL = process.env.PLAYWRIGHT_BASE_URL ?? `http://127.0.0.1:${port}`;
export default defineConfig({testDir:"./tests",fullyParallel:true,use:{baseURL},webServer:process.env.PLAYWRIGHT_BASE_URL ? undefined : {command:`npm run dev -- --port ${port}`,url:baseURL,reuseExistingServer:false,timeout:120000,env:{RTDP_DEMO_BACKEND_URL:"",RTDP_DEMO_SERVICE_TOKEN:""}}});
