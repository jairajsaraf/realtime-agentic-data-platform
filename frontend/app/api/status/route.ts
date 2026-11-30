import { proxy } from "../../../lib/proxy";
export const maxDuration = 300;
export async function GET() { return proxy("status"); }
