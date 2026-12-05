import {defineConfig} from "@playwright/test";
export default defineConfig({testDir:"./tests",testMatch:["map-data.spec.ts","callsign.spec.ts","format.spec.ts"]});
