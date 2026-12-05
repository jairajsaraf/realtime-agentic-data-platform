// Server-safe: the layout imports this, so it must not pull in React hooks.
export const THEME_KEY = "rtdp-theme";

// Runs before first paint. Storage and matchMedia are read separately so a storage error still reaches the OS fallback.
export const themeScript = `(function(){var d=document.documentElement,m="light",s=null,q=null;try{s=localStorage.getItem("${THEME_KEY}")}catch(e){}try{q=matchMedia("(prefers-color-scheme: dark)")}catch(e){}if(s==="dark"||s==="light"){m=s}else{if(q&&q.matches)m="dark";if(q&&q.addEventListener)q.addEventListener("change",function(e){if(!d.hasAttribute("data-chosen"))d.setAttribute("data-mode",e.matches?"dark":"light")})}d.setAttribute("data-mode",m);if(s)d.setAttribute("data-chosen","")})()`;

