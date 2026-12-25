// Runs before the page is drawn, so a saved dark theme does not flash white.
try { const t = localStorage.getItem("theme"); if (t === "light" || t === "dark") document.documentElement.dataset.theme = t; } catch { /* storage off */ }
