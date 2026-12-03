// Minimal WHATWG SSE parser: feed text chunks, receives (event, data) per dispatched frame.
export function sseParser(emit: (kind: string, data: string) => void) {
    let tail = "", kind = "", data: string[] = [];
    const line = (l: string) => {
        if (l === "") { if (data.length) emit(kind || "message", data.join("\n")); kind = ""; data = []; return; }
        if (l[0] === ":") return;
        const c = l.indexOf(":"), field = c < 0 ? l : l.slice(0, c); let v = c < 0 ? "" : l.slice(c + 1); if (v[0] === " ") v = v.slice(1);
        if (field === "event") kind = v; else if (field === "data") data.push(v);
    };
    return (chunk: string, final = false) => {
        tail += chunk; const held = !final && tail.endsWith("\r"), lines = (held ? tail.slice(0, -1) : tail).split(/\r\n|\r|\n/);
        tail = final ? "" : lines.pop()! + (held ? "\r" : ""); lines.forEach(line); if (final) line("");
    };
}
