(() => {
    const app = document.getElementById("app-main");
    const guestGrid = app.querySelector(".video-grid[data-next]");
    const searchForm = document.getElementById("search-form");
    const searchInput = document.getElementById("global-search");
    const uploadLink = document.getElementById("upload-link");
    const accountLink = document.getElementById("account-link");
    const serviceUrl = port => window.MICROTUBE_URLS?.[port] || `${location.protocol}//${location.hostname}:${port}/`;
    uploadLink.href = serviceUrl(8082);
    accountLink.href = serviceUrl(8083);
    document.getElementById("status-link").href = serviceUrl(8081);

    const escapeHtml = value => String(value ?? "").replace(/[&<>"']/g, char => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
    })[char]);
    let navigation = 0;
    let releasePlayer;
    let releaseProgress;
    let hlsLibrary;
    let catalogObserver;

    async function refreshSession() {
        uploadLink.hidden = true;
        accountLink.href = serviceUrl(8083);
        try {
            const response = await fetch("/api/auth/me", {cache: "no-store"});
            if (response.ok && (await response.json()).login_hash) {
                uploadLink.hidden = false;
                accountLink.href = "/?channel=me";
                return true;
            }
        } catch {}
        return false;
    }

    let session = guestGrid ? Promise.resolve(false) : refreshSession();
    window.addEventListener("pageshow", event => {
        if (!event.persisted) return;
        session = refreshSession();
        if (releaseProgress) route();
    });

    function formatDuration(seconds) {
        if (!Number.isFinite(seconds) || seconds <= 0) return null;
        const total = Math.floor(seconds);
        const hours = Math.floor(total / 3600);
        const minutes = Math.floor(total / 60) % 60;
        const remainder = String(total % 60).padStart(2, "0");
        return hours ? `${hours}:${String(minutes).padStart(2, "0")}:${remainder}` : `${minutes}:${remainder}`;
    }

    function card(video) {
        const id = encodeURIComponent(video.id);
        const revision = video.thumbnail_version ? "&v=" + encodeURIComponent(video.thumbnail_version) : "";
        const duration = formatDuration(video.duration_seconds);
        const stamp = duration
            ? `<time class="duration" datetime="PT${Math.floor(video.duration_seconds)}S">${duration}</time>`
            : '<span class="duration" aria-label="Duration unavailable">--:--</span>';
        return `<a class="video-card" href="/?video=${id}">
            <div class="thumbnail">
                <img src="/api/video/thumbnail?id=${id}${revision}" alt="" loading="lazy" decoding="async">
                <span hidden>Preview unavailable</span>
                ${stamp}</div>
            <h3>${escapeHtml(video.title || "Video on MicroTube")}</h3></a>`;
    }

    function channelUrl(handle) {
        return "/?channel=" + encodeURIComponent("@" + handle);
    }

    function channelLink(channel) {
        return channel ? `<a href="${channelUrl(channel.handle)}">${escapeHtml(channel.name)}</a>` : "";
    }

    async function loadSearch(query, grid, status, version) {
        const channels = query.startsWith("@");
        if (channels && !/^@[a-z0-9_]{1,40}$/i.test(query)) {
            status.textContent = "Enter a channel handle.";
            return;
        }
        try {
            const params = new URLSearchParams(channels ? {q: query} : {req: query});
            const endpoint = channels ? "/api/auth/channels" : "/api/search";
            const response = await fetch(`${endpoint}?${params}`);
            if (version !== navigation) return;
            if (response.status === 401) {
                const signIn = document.createElement("a");
                signIn.href = serviceUrl(8083);
                signIn.textContent = "Sign in";
                status.replaceChildren(signIn, " to search videos.");
                return;
            }
            if (!response.ok) throw new Error();
            const results = await response.json();
            if (version !== navigation) return;
            grid.innerHTML = channels
                ? results.map(channel => `<article><h2>${channelLink(channel)}</h2>
                    <p>@${escapeHtml(channel.handle)}</p></article>`).join("")
                : results.map(video =>
                    `<article>${card(video)}${channelLink(video.channel)}</article>`).join("");
            status.textContent = results.length ? "" : channels ? "No matching channels." : "No matching videos.";
            status.hidden = results.length > 0;
        } catch {
            if (version !== navigation) return;
            status.textContent = "Could not search. Try again.";
            status.setAttribute("role", "alert");
        }
    }

    function renderHome(params, version) {
        const query = (params.get("search") || "").trim();
        searchInput.value = query;
        document.title = query ? `Search for “${query}” — MicroTube` : "MicroTube";
        if (version === 1 && guestGrid && !query) {
            loadGrid(guestGrid, app.querySelector(".catalog-status"), version, "/api/video/feed");
            return;
        }
        app.innerHTML = `<nav class="category-bar" aria-label="Feed">
            <a href="/" aria-current="page">Home</a></nav>
            ${query ? `<h1 class="search-heading">Search results for “${escapeHtml(query)}”</h1>` : ""}
            <div class="video-grid"></div>
            <p class="catalog-status" role="status">${query ? "Searching videos..." : "Loading videos..."}</p>`;
        const grid = app.querySelector(".video-grid");
        const status = app.querySelector(".catalog-status");
        if (query) {
            loadSearch(query, grid, status, version);
            return;
        }
        loadGrid(grid, status, version, "/api/video/feed");
    }

    function loadGrid(grid, status, version, endpoint, draw = card, first = null, empty = "No videos yet") {
        let cursor = JSON.parse(grid.dataset.next || "{}");
        let loading = false;
        let finished = cursor === null;
        let visible = grid.children.length;
        const observer = new IntersectionObserver(entries => {
            if (entries.some(entry => entry.isIntersecting)) loadNext();
        }, {rootMargin: "300px"});
        catalogObserver = observer;

        async function loadNext() {
            if (loading || finished || version !== navigation) return;
            loading = true;
            observer.unobserve(status);
            status.textContent = "Loading videos...";
            try {
                const target = new URL(endpoint, location.origin);
                Object.entries(cursor).forEach(([key, value]) => target.searchParams.set(key, value));
                const page = first || await api(target);
                first = null;
                if (version !== navigation) return;
                grid.insertAdjacentHTML("beforeend", page.items.map(draw).join(""));
                visible += page.items.length;
                cursor = page.next;
                finished = cursor === null;
                status.innerHTML = finished && visible === 0 ? empty : "";
                status.hidden = finished && visible > 0;
            } catch {
                if (version !== navigation) return;
                status.textContent = "Could not load videos. Reload the page to retry.";
                status.setAttribute("role", "alert");
                finished = true;
            } finally {
                loading = false;
                if (version === navigation && !finished) observer.observe(status);
            }
        }

        if (!finished) {
            if (visible) observer.observe(status);
            else loadNext();
        }
    }

    async function api(url, options) {
        const response = await fetch(url, options);
        if (!response.ok) {
            const {detail} = await response.json().catch(() => ({}));
            throw Object.assign(new Error(typeof detail === "string" ? detail : "Request failed. Try again."),
                                {status: response.status});
        }
        return response.status === 204 ? null : response.json();
    }

    function editDialog(title, fields, endpoint, onSave = route) {
        const dialog = document.createElement("dialog");
        dialog.innerHTML = `<form><h2>${title}</h2>${fields}<p role="alert" hidden></p>
            <button type="submit">Save</button> <button type="button">Cancel</button></form>`;
        const form = dialog.querySelector("form");
        form.querySelector('[type="button"]').onclick = () => dialog.close();
        form.onsubmit = async event => {
            event.preventDefault();
            const save = form.querySelector('[type="submit"]');
            save.disabled = true;
            try {
                const saved = await api(endpoint, {method: "POST", body: new FormData(form)});
                if (!dialog.isConnected) return;
                dialog.close();
                onSave(saved);
            } catch (error) {
                const message = form.querySelector('[role="alert"]');
                message.textContent = error.message;
                message.hidden = false;
            } finally {
                save.disabled = false;
            }
        };
        dialog.onclose = () => dialog.remove();
        app.append(dialog);
        dialog.showModal();
    }

    async function renderChannel(id, version) {
        app.innerHTML = '<p class="notice" role="status">Loading channel...</p>';
        let page;
        try {
            page = await api("/api/video/channel?id=" + encodeURIComponent(id));
        } catch (error) {
            if (version !== navigation) return;
            if (error.status === 401) location.assign(serviceUrl(8083));
            else app.querySelector("p").textContent = error.message;
            return;
        }
        if (version !== navigation) return;
        const {channel, is_owner: owner} = page;
        const query = encodeURIComponent(channel.id);
        if (id === "me") history.replaceState({}, "", channelUrl(channel.handle));
        document.title = `${channel.name} — MicroTube`;
        app.innerHTML = `<section class="channel-page">
            ${owner ? `<div class="channel-tools"><h2>Manage channel</h2><button data-action="profile">Edit channel</button>
                <a class="button" href="${escapeHtml(serviceUrl(8083))}">Account settings</a> <button data-action="logout" data-session-change>Sign out</button></div>` : ""}
            <h1>${escapeHtml(channel.name)}</h1>
            <p class="channel-handle">@${escapeHtml(channel.handle)}</p>
            ${channel.description ? `<p class="description">${escapeHtml(channel.description)}</p>` : ""}
            <h2 class="channel-videos">Videos</h2><div class="video-grid"></div>
            <p class="catalog-status" role="status"></p><p role="alert" hidden></p></section>`;
        const section = app.querySelector("section");
        const draw = video => owner ? `<article>${card(video)}<p class="channel-actions" data-id="${encodeURIComponent(video.id)}">
            <button data-action="edit">Edit</button> <button data-action="delete">Delete</button></p></article>` : card(video);
        loadGrid(section.querySelector(".video-grid"), section.querySelector(".catalog-status"), version,
                 "/api/video/channel?id=" + query, draw, page,
                 owner ? `<a href="${escapeHtml(serviceUrl(8082))}">Upload your first video</a>` : "No videos yet");
        if (!owner) return;
        section.onclick = async event => {
            const button = event.target.closest("button[data-action]");
            if (!button || button.disabled) return;
            const {action} = button.dataset;
            const video = button.parentElement.dataset.id;
            const endpoint = "/api/upload/videos/" + video;
            button.disabled = true;
            try {
                if (action === "profile") {
                    editDialog("Edit channel", `<label>Name<input name="name" maxlength="80" value="${escapeHtml(channel.name)}"></label>
                        <label>Channel handle<input name="handle" required pattern="@?[A-Za-z0-9_]{3,40}" value="@${escapeHtml(channel.handle)}"></label>
                        <label>Description<textarea name="description" maxlength="500">${escapeHtml(channel.description)}</textarea></label>`, "/api/auth/channel", profile => {
                        history.replaceState({}, "", channelUrl(profile.handle));
                        route();
                    });
                } else if (action === "logout") {
                    await api("/api/auth/logout", {method: "POST"});
                    location.reload();
                } else if (action === "edit") {
                    const details = await api("/api/video/metadata?id=" + video, {cache: "no-store"});
                    if (version !== navigation) return;
                    editDialog("Edit video", `<label>Video title<input name="title" required value="${escapeHtml(details.title)}"></label>
                        <label>Description<textarea name="description">${escapeHtml(details.description)}</textarea></label>
                        <label>Tags<input name="tags" value="${escapeHtml(details.tags.join(" "))}"></label>
                        <label>Thumbnail<input name="thumbnail" type="file" accept="image/jpeg,image/png,image/webp"></label>`, endpoint);
                } else if (window.confirm(`Delete “${button.closest("article").querySelector("h3").textContent}”?`)) {
                    await api(endpoint, {method: "DELETE"});
                    route();
                }
            } catch (error) {
                const message = section.querySelector('[role="alert"]');
                message.textContent = error.message;
                message.hidden = false;
            } finally {
                button.disabled = false;
            }
        };
    }

    function loadHls() {
        if (!hlsLibrary) {
            hlsLibrary = new Promise(resolve => {
                const script = document.createElement("script");
                script.src = "/vendor/hls.js";
                script.onload = () => resolve(window.Hls);
                script.onerror = () => {
                    hlsLibrary = null;
                    script.remove();
                    resolve(null);
                };
                document.head.append(script);
            });
        }
        return hlsLibrary;
    }

    async function playStream(player, playback, original, version, rememberPlayback) {
        const Hls = await loadHls();
        if (version !== navigation) return;
        const field = document.createElement("label");
        field.className = "playback-quality";
        field.append("Quality");
        const quality = document.createElement("select");
        quality.add(new Option("Auto", "-1"));
        const addQuality = (height, index) => quality.add(new Option(height === 2160 ? "4K" : height + "p", index));
        field.append(quality);

        const switchSource = url => {
            const position = player.currentTime;
            const resume = !player.paused;
            rememberPlayback();
            releasePlayer?.();
            releasePlayer = null;
            player.onloadedmetadata = () => {
                player.onloadedmetadata = null;
                if (position > 0) player.currentTime = position;
                if (resume) player.play().catch(() => {});
            };
            player.src = url;
        };

        if (Hls?.isSupported()) {
            const hls = new Hls({
                startLevel: 0, capLevelToPlayerSize: true, lowLatencyMode: false,
                maxBufferLength: 60, maxMaxBufferLength: 120, backBufferLength: 15,
            });
            releasePlayer = () => hls.destroy();
            hls.on(Hls.Events.MANIFEST_PARSED, () => {
                hls.levels.forEach((level, index) => addQuality(Math.min(level.width, level.height), index));
                player.parentElement.after(field);
            });
            hls.on(Hls.Events.ERROR, (_event, error) => {
                if (!error.fatal) return;
                field.remove();
                switchSource(original);
            });
            quality.addEventListener("change", () => {
                const level = Number(quality.value);
                if (level === -1 || player.readyState < HTMLMediaElement.HAVE_CURRENT_DATA || hls.currentLevel === level) {
                    hls.loadLevel = level;
                } else {
                    hls.currentLevel = level;
                }
            });
            hls.loadSource(playback.master);
            hls.attachMedia(player);
        } else if (player.canPlayType("application/vnd.apple.mpegurl")) {
            playback.variants.forEach((variant, index) => addQuality(variant.height, index));
            player.parentElement.after(field);
            player.src = playback.master;
            quality.addEventListener("change", () => switchSource(playback.variants[quality.value]?.url || playback.master));
            player.addEventListener("error", () => {
                field.remove();
                switchSource(original);
            }, {once: true});
        } else {
            player.src = original;
        }
    }

    function trackPlaybackProgress(player, id) {
        const url = `/api/video/progress?id=${encodeURIComponent(id)}`;
        const controller = new AbortController();
        const {signal} = controller;
        let playbackKey;
        let resumeAt;
        let sentPosition;
        let nextSaveAt = 0;

        function restorePosition() {
            if (!Number.isFinite(resumeAt) || !player.readyState || !Number.isFinite(player.duration)) return;
            const position = resumeAt;
            resumeAt = null;
            if (player.currentTime === 0 && !player.played.length && position > 0 && position < player.duration) {
                player.currentTime = position;
            }
        }

        async function loadPosition() {
            try {
                if (!await session || signal.aborted) return;
                const response = await fetch(url, {cache: "no-store", signal});
                if (!response.ok) return;
                const progress = await response.json();
                if (signal.aborted) return;
                playbackKey = progress.playback_key;
                resumeAt = sentPosition = progress.position_seconds;
                restorePosition();
                if (player.ended) savePosition();
            } catch {}
        }

        async function savePosition() {
            if (!playbackKey || !player.played.length || player.seeking || !Number.isFinite(player.currentTime)) return;
            const position = player.ended ? null : Math.floor(player.currentTime * 10) / 10;
            if (position === sentPosition) return;
            sentPosition = position;
            nextSaveAt = Date.now() + 15000;
            try {
                const response = await fetch(url, {
                    method: "POST", keepalive: true,
                    headers: {"Content-Type": "application/json"},
                    body: JSON.stringify({position_seconds: position, playback_key: playbackKey}),
                });
                if (response.status === 401 || response.status === 409) playbackKey = null;
                if (response.ok) return;
            } catch {}
            if (sentPosition === position) sentPosition = undefined;
        }

        player.addEventListener("loadedmetadata", restorePosition, {signal});
        player.addEventListener("durationchange", restorePosition, {signal});
        player.addEventListener("timeupdate", () => {
            if (!player.paused && Date.now() >= nextSaveAt) savePosition();
        }, {signal});
        for (const event of ["pause", "ended", "seeked"]) player.addEventListener(event, savePosition, {signal});
        document.addEventListener("visibilitychange", () => {
            if (document.hidden) savePosition();
        }, {signal});
        window.addEventListener("pagehide", savePosition, {signal});
        loadPosition();
        return () => {
            savePosition();
            controller.abort();
        };
    }

    async function renderWatch(params, version) {
        const id = params.get("video");
        if (!/^[A-Za-z0-9_-]{8}$/.test(id || "")) {
            document.title = "Video not found — MicroTube";
            app.innerHTML = '<div class="empty-state"><h1>Video not found</h1><a href="/">Back to catalog</a></div>';
            return;
        }
        let details;
        app.innerHTML = '<p class="notice" role="status">Loading video...</p>';
        try {
            const response = await fetch(`/api/video/metadata?id=${encodeURIComponent(id)}`);
            if (!response.ok) {
                const error = new Error();
                error.status = response.status;
                throw error;
            }
            details = await response.json();
        } catch (error) {
            if (version !== navigation) return;
            const message = error.status === 404 ? "Video not found" : "Could not load video details";
            document.title = `${message} — MicroTube`;
            app.innerHTML = `<div class="empty-state" role="alert"><h1>${message}</h1>
                <a href="/">Back to catalog</a></div>`;
            return;
        }
        if (version !== navigation) return;
        const title = details.title || "Video on MicroTube";
        const description = details.description || "";
        const tags = details.tags || [];
        document.title = `${title} — MicroTube`;
        app.innerHTML = `<div class="watch-layout"><section class="video-detail">
            <div class="player-frame"><video controls playsinline preload="metadata" aria-label="Video player"></video></div>
            <h1>${escapeHtml(title)}</h1>
            ${details.channel ? `<p>${channelLink(details.channel)}</p>` : ""}
            <nav class="tags" aria-label="Tags">${tags.map(tag => `<a href="/?search=${encodeURIComponent(tag)}">#${escapeHtml(tag)}</a>`).join("")}</nav>
            ${description ? `<p class="description">${escapeHtml(description)}</p>` : ""}
            <p class="notice" id="video-error" role="status" hidden>Could not play the video. Check its ID and the service availability.</p>
            <a class="back-link" href="/">← Back to catalog</a>
        </section><aside class="related" aria-labelledby="related-title">
            <h2 id="related-title">Related videos</h2>
            <div class="related-list">
                <p class="related-note" role="status">Loading related videos...</p>
            </div>
        </aside></div>`;
        const player = app.querySelector("video");
        releaseProgress = trackPlaybackProgress(player, id);
        const videoError = app.querySelector("#video-error");
        player.addEventListener("error", () => { videoError.hidden = false; });
        player.addEventListener("loadeddata", () => { videoError.hidden = true; });
        const original = `/api/video/videos?id=${encodeURIComponent(id)}`;
        const earlierRanges = [];
        const playedRanges = () => {
            const played = player.played;
            return Array.from({length: played.length}, (_, index) => [played.start(index), played.end(index)]);
        };
        if (details.playback) playStream(player, details.playback, original, version,
                                        () => earlierRanges.push(...playedRanges()));
        else player.src = original;
        let nextReportAt = 0;
        player.addEventListener("timeupdate", async () => {
            if (Date.now() < nextReportAt || !Number.isFinite(player.duration) || player.duration <= 0) return;
            let seconds = 0;
            let end = 0;
            for (const [start, stop] of earlierRanges.concat(playedRanges()).sort((a, b) => a[0] - b[0])) {
                seconds += Math.max(0, stop - Math.max(start, end));
                end = Math.max(end, stop);
            }
            if (seconds < Math.min(30, player.duration / 2)) return;
            nextReportAt = Infinity;
            try {
                const response = await fetch(`/api/video/history?id=${encodeURIComponent(id)}`, {
                    method: "POST", keepalive: true
                });
                if (response.status < 500) return;
            } catch {}
            nextReportAt = Date.now() + 5000;
        });

        const related = app.querySelector(".related-list");
        const note = related.querySelector(".related-note");
        try {
            const response = await fetch(`/api/video/related?id=${encodeURIComponent(id)}`);
            if (!response.ok) throw new Error();
            const {items} = await response.json();
            if (version !== navigation) return;
            if (items.length) related.innerHTML = items.map(card).join("");
            else note.textContent = "No related videos yet.";
        } catch {
            if (version === navigation) note.textContent = "Could not load related videos.";
        }
    }

    function route() {
        releaseProgress?.();
        releaseProgress = null;
        releasePlayer?.();
        releasePlayer = null;
        catalogObserver?.disconnect();
        const version = ++navigation;
        const params = new URLSearchParams(location.search);
        if (params.has("video")) renderWatch(params, version);
        else if (params.has("channel")) renderChannel(params.get("channel"), version);
        else renderHome(params, version);
    }

    searchForm.addEventListener("submit", event => {
        event.preventDefault();
        const query = searchInput.value.trim();
        const target = query ? '/?search=' + encodeURIComponent(query) : '/';
        history.pushState({}, "", target);
        route();
    });
    window.addEventListener("popstate", route);
    function missingPreview(image) {
        image.hidden = true;
        image.nextElementSibling.hidden = false;
    }

    app.addEventListener("error", event => {
        if (event.target.matches(".thumbnail img")) missingPreview(event.target);
    }, true);
    for (const image of app.querySelectorAll(".thumbnail img")) {
        if (image.complete && !image.naturalWidth) missingPreview(image);
    }
    route();
})();
