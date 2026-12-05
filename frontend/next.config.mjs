// A second dev server (the embed test project) needs its own build dir.
export default { distDir: process.env.PW_NEXT_DIST_DIR || ".next" };
