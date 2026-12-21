try {
    const root = document.documentElement;
    root.dataset.theme = localStorage.getItem('scout.theme') || 'light';
    root.dataset.rail = localStorage.getItem('scout.rail') || (innerWidth < 1220 ? 'mini' : 'full');
} catch { /* Storage is optional. */ }
