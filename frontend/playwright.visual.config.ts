import {defineConfig} from "@playwright/test";
// Screenshot capture, run by hand against a running frontend; never part of `npm test`.
export default defineConfig({testDir:"./tests/visual",fullyParallel:false,workers:1,use:{baseURL:process.env.PLAYWRIGHT_BASE_URL}});
