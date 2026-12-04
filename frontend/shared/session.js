(() => {
    let nextRefreshAt = 0;
    let refreshing = false;

    async function renewOnActivity(event) {
        if (!event.isTrusted || event.repeat || document.hidden || refreshing || performance.now() < nextRefreshAt ||
            event.target?.closest?.("[data-session-change]")) return;

        refreshing = true;
        nextRefreshAt = performance.now() + 1000;
        try {
            const response = await fetch("/api/auth/refresh", {method: "POST", cache: "no-store", keepalive: true});
            if (response.status === 401) nextRefreshAt = performance.now() + 30000;
            if (response.ok) {
                const {expires_in} = await response.json();
                nextRefreshAt = performance.now() + Math.min(15000, expires_in * 250);
            }
        } catch {} finally {
            refreshing = false;
        }
    }

    for (const event of ["click", "keydown", "wheel", "touchmove"]) {
        window.addEventListener(event, renewOnActivity, {capture: true, passive: true});
    }
})();
