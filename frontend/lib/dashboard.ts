export function dashboardUrl(value?: string) { try {
    const u = new URL(value ?? "");
    return u.protocol === "https:" && !u.username && !u.password && (u.hostname === "datadoghq.com" || u.hostname.endsWith(".datadoghq.com")) ? u.href : null;
}
catch {
    return null;
} }
