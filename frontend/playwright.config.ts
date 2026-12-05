import {defineConfig} from "@playwright/test";
const port = process.env.PW_PORT ?? "3000";
const embedPort = String(Number(port) + 100);
const external = process.env.PLAYWRIGHT_BASE_URL;
const baseURL = external ?? `http://127.0.0.1:${port}`;
const embedURL = `http://127.0.0.1:${embedPort}`;
const server = (p: string, url: string, env: Record<string, string>) => ({command:`npm run dev -- --port ${p}`,url,reuseExistingServer:false,timeout:120000,env:{RTDP_DEMO_BACKEND_URL:"",RTDP_DEMO_SERVICE_TOKEN:"",...env}});
// The embed project needs its own server with a Datadog embed URL configured; it is left out when PLAYWRIGHT_BASE_URL points at an external server.
const main = {name:"main",use:{baseURL}};
const embed = {name:"embed",testDir:"./tests/embed",testIgnore:[],use:{baseURL:embedURL}};
export default defineConfig({
  testDir:"./tests",fullyParallel:true,testIgnore:["**/visual/**","**/embed/**"],
  projects:external ? [main] : [main, embed],
  webServer:external ? undefined : [server(port,baseURL,{}),server(embedPort,embedURL,{RTDP_DATADOG_EMBED_URL:"https://app.datadoghq.com/embed/fake-dashboard",PW_NEXT_DIST_DIR:".next-embed"})],
});
