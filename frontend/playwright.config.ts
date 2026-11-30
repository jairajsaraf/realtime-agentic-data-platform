import {defineConfig} from "@playwright/test";
const baseURL = process.env.PLAYWRIGHT_BASE_URL ?? "http://127.0.0.1:3000";
export default defineConfig({testDir:"./tests",fullyParallel:true,use:{baseURL},webServer:process.env.PLAYWRIGHT_BASE_URL ? undefined : {command:"npm run dev",url:baseURL,reuseExistingServer:false,timeout:120000,env:{RTDP_DEMO_BACKEND_URL:"",RTDP_DEMO_SERVICE_TOKEN:""}}});
