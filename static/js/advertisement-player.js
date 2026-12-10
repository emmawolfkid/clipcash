/* ADS-02 presentation only. No viewing heartbeats, reward evidence or billing. */
(function () {
  "use strict";
  const root = document.getElementById("advertisement-player");
  if (!root || document.getElementById("watch-panel")) return;
  const originalBox = document.querySelector(".video-detail .player");
  const originalElement = originalBox.querySelector("video, iframe");
  if (!originalElement) return;
  const start = root.querySelector(".ad-start"), status = root.querySelector(".ad-status");
  const timed = root.querySelector(".member-ad--timed"), banner = root.querySelector(".member-ad--banner");
  const origins = ["https://iframe.mediadelivery.net", "https://player.mediadelivery.net"];
  let context = null, busy = false, begun = false, disposed = false, midDone = false, postDone = false;
  let nextMid = 30, bannerId = "", bannerBusy = false, active = null;
  const aborters = new Set(), cleanups = new Set();
  function text(tag, value, cls) { const el = document.createElement(tag); el.textContent = value; if (cls) el.className = cls; return el; }
  async function api(data) {
    const abort = new AbortController(); aborters.add(abort);
    const timeout = setTimeout(() => abort.abort(), 4500);
    const csrf = (document.cookie.match(/(?:^|; )csrftoken=([^;]+)/) || [])[1] || "";
    try {
      const response = await fetch(root.dataset.endpoint, {method: "POST", credentials: "same-origin",
        headers: {"Content-Type": "application/json", "X-CSRFToken": decodeURIComponent(csrf)},
        body: JSON.stringify(data), signal: abort.signal});
      if (!response.ok) throw new Error("unavailable");
      return await response.json();
    } finally { clearTimeout(timeout); aborters.delete(abort); }
  }
  function adapter(el, callbacks) {
    const state = {position: 0, playing: false, ready: false};
    const removers = [];
    let pendingSeek = null;
    function on(target, name, fn) { target.addEventListener(name, fn); removers.push(() => target.removeEventListener(name, fn)); }
    function notify(name, value) {
      if (name === "ready") {
        state.ready = true;
        if (pendingSeek !== null) { command("setCurrentTime", pendingSeek); pendingSeek = null; }
      }
      if (name === "play") state.playing = true;
      if (["pause", "ended", "waiting", "error"].includes(name)) state.playing = false;
      if (Number.isFinite(value)) state.position = value;
      if (callbacks[name]) callbacks[name](state);
    }
    let command;
    if (el.tagName === "VIDEO") {
      ["loadeddata", "play", "playing", "pause", "waiting", "ended", "error", "seeking", "seeked", "timeupdate"].forEach(name =>
        on(el, name, () => notify(name === "loadeddata" ? "ready" : name === "playing" ? "play" : name, el.currentTime)));
      command = (method, value) => {
        if (method === "play") return el.play();
        if (method === "pause") el.pause();
        if (method === "setCurrentTime") {
          if (el.readyState > 0) el.currentTime = value;
          else on(el, "loadedmetadata", () => { el.currentTime = value; });
        }
        return Promise.resolve();
      };
    } else {
      const origin = new URL(el.src, window.location.href).origin;
      const supported = origins.includes(origin);
      function send(method, value, listener) {
        if (supported && el.contentWindow) el.contentWindow.postMessage(JSON.stringify({context: "player.js",
          version: "0.0.11", method, value, listener}), origin);
      }
      function listen() { ["ready", "play", "pause", "ended", "timeupdate", "error", "seeked"].forEach(name => send("addEventListener", name, name)); }
      on(el, "load", listen); listen();
      on(window, "message", event => {
        if (!supported || event.origin !== origin || event.source !== el.contentWindow) return;
        let data = event.data;
        if (typeof data === "string") { try { data = JSON.parse(data); } catch (_) { return; } }
        if (!data || data.context !== "player.js") return;
        if (data.event === "ready") listen();
        notify(data.event, data.value && data.value.seconds);
      });
      command = (method, value) => { send(method, value); return supported ? Promise.resolve() : Promise.reject(new Error("unsupported")); };
    }
    return {state, play: () => command("play"), pause: () => command("pause"),
      seek: seconds => {
        if (el.tagName === "IFRAME" && !state.ready) { pendingSeek = seconds; return; }
        return command("setCurrentTime", seconds);
      }, destroy: () => removers.forEach(fn => fn())};
  }
  function resume() {
    originalBox.classList.remove("ad-original-paused");
    if (postDone || disposed) return;
    original.play().catch(() => { start.hidden = false; start.textContent = root.dataset.continue; });
    // Some iframe players cannot report an autoplay rejection. Offer an explicit
    // user gesture when supported play/timeupdate events have not arrived.
    setTimeout(() => { if (!original.state.playing && !busy && !postDone && !disposed) {
      start.hidden = false; start.textContent = root.dataset.continue;
    } }, 2000);
  }
  async function select(placement, previous) {
    const data = await api({action: "select", context, placement, previous: previous || "",
      position: Math.max(0, Math.floor(original.state.position * 1000)), ended: placement === "POST_ROLL"});
    return data.advertisement;
  }
  function presentation(ad, region, isBanner) {
    return new Promise(resolve => {
      region.replaceChildren(); region.hidden = false;
      const header = text("div", "", "member-ad__header");
      header.append(text("span", isBanner ? root.dataset.sponsored : root.dataset.advertisement, "member-ad__label"), text("span", ad.advertiser));
      const countdown = text("span", "");
      if (!isBanner) header.append(countdown);
      region.append(header);
      let media;
      if (ad.kind === "picture") { media = document.createElement("img"); media.alt = ad.title; }
      else if (ad.kind === "iframe") { media = document.createElement("iframe"); media.title = ad.title; media.allow = "autoplay; encrypted-media; fullscreen"; media.allowFullscreen = true; }
      else { media = document.createElement("video"); media.playsInline = true; media.preload = "auto"; media.controls = false; }
      media.className = "member-ad__media";
      media.src = ad.media;
      const actions = text("div", "", "member-ad__actions");
      const play = text("button", root.dataset.play, "button button--secondary"); play.type = "button"; play.hidden = true;
      const skip = text("button", root.dataset.skip, "button button--secondary"); skip.type = "button"; skip.hidden = !ad.skip || ad.kind === "picture"; skip.disabled = true;
      actions.append(play, skip);
      if (ad.destination && /^https?:\/\//i.test(ad.destination)) {
        const link = text("a", ad.cta, "button"); link.href = ad.destination;
        link.target = "_blank"; link.rel = "noopener noreferrer nofollow sponsored";
        link.addEventListener("click", () => send("click")); actions.append(link);
      }
      region.append(media, text("h2", ad.title), text("p", ad.description), actions);
      if (!isBanner) region.scrollIntoView({block: "nearest", behavior: "auto"});
      ad.started = ad.state === "STARTED";
      let sequence = ad.sequence, chain = Promise.resolve(), finished = false, loaded = false, elapsed = 0;
      let previousPosition = 0, lastTick = performance.now(), lastProgress = performance.now(), player = null;
      let lastMovement = performance.now(), pausedByUser = false;
      let presentationSent = false;
      function visibleFraction() {
        const box = media.getBoundingClientRect();
        if (document.hidden || !box.width || !box.height) return 0;
        const width = Math.max(0, Math.min(box.right, innerWidth) - Math.max(0, box.left));
        const height = Math.max(0, Math.min(box.bottom, innerHeight) - Math.max(0, box.top));
        return Math.min(1, width * height / (box.width * box.height));
      }
      function present() {
        if (!loaded || visibleFraction() < 0.5) return;
        if (!presentationSent) { presentationSent = true; send("presented"); }
        if (player && player.state.playing && !ad.started) { ad.started = true; send("started"); }
      }
      function visibility() {
        lastTick = performance.now();
        if (document.hidden && player) player.pause();
      }
      document.addEventListener("visibilitychange", visibility);
      function send(event) {
        const body = {action: "event", authorization: ad.authorization, event, sequence: ++sequence,
          position: Math.floor(elapsed * 1000), visible: !document.hidden, ready: loaded,
          visible_fraction: visibleFraction()};
        chain = chain.then(() => api(body));
        chain.catch(() => { if (!finished) finish("failed"); });
        return chain;
      }
      function cleanup() {
        clearInterval(ticker); clearTimeout(deadline); cleanups.delete(cancel);
        document.removeEventListener("visibilitychange", visibility);
        if (player) { player.pause(); player.destroy(); }
        media.removeAttribute("src"); if (media.tagName === "VIDEO") media.load();
        region.hidden = true; region.replaceChildren();
      }
      function finish(event) {
        if (finished) return; finished = true;
        send(event).catch(() => {}).finally(() => { cleanup(); resolve(); });
      }
      const cancel = () => { finished = true; cleanup(); resolve(); }; cleanups.add(cancel);
      function ready() {
        if (loaded) return; loaded = true; lastTick = performance.now(); lastMovement = performance.now();
        if (!isBanner) status.textContent = "";
        present();
        if (player) player.play().catch(() => { play.hidden = false; });
      }
      if (ad.kind === "picture") { media.addEventListener("load", ready, {once: true}); media.addEventListener("error", () => finish("failed"), {once: true}); }
      else {
        player = adapter(media, {ready, play: () => { ready(); play.hidden = false; play.textContent = root.dataset.pause; present(); },
          pause: () => { play.hidden = false; play.textContent = root.dataset.play; },
          timeupdate: state => {
            const delta = state.position - previousPosition;
            if (state.playing && delta > 0 && delta < 1.6 && !document.hidden) elapsed += delta;
            if (delta > 0) lastMovement = performance.now(); previousPosition = state.position;
          }, ended: () => finish("completed"), error: () => finish("failed")});
        play.addEventListener("click", () => {
          pausedByUser = player.state.playing;
          if (pausedByUser) player.pause();
          else { lastMovement = performance.now(); player.play().catch(() => finish("failed")); }
        });
      }
      skip.addEventListener("click", () => { if (elapsed >= ad.skip) finish("skipped"); });
      const deadline = setTimeout(() => finish("failed"), Math.min(360, ad.seconds + 45) * 1000);
      const ticker = setInterval(() => {
        if (finished) return;
        const now = performance.now(), delta = Math.min(1, (now - lastTick) / 1000); lastTick = now;
        present();
        if (loaded && !document.hidden && visibleFraction() >= 0.5 && ad.kind === "picture") elapsed += delta;
        countdown.textContent = Math.max(0, Math.ceil(ad.seconds - elapsed)) + " " + root.dataset.remaining;
        skip.disabled = elapsed < ad.skip;
        if (document.hidden && player) player.pause();
        if (ad.kind === "picture" && elapsed >= ad.seconds) finish("completed");
        if (!loaded && now - lastMovement > 10000) finish("failed");
        if (loaded && player && now - lastMovement > 10000 && !document.hidden) { play.hidden = false; }
        if (loaded && player && now - lastMovement > 25000 && !document.hidden && !pausedByUser) finish("failed");
        if (loaded && now - lastProgress > 12000) { lastProgress = now; send("progress"); }
      }, 250);
      if (!isBanner) active = {cancel};
    });
  }
  async function interrupt(placement) {
    if (busy || disposed) return;
    busy = true;
    if (placement === "PRE_ROLL") original.pause();
    try {
      const ad = await select(placement);
      if (ad && !(placement === "MID_ROLL" && postDone)) {
        original.pause(); originalBox.classList.add("ad-original-paused");
        await presentation(ad, timed, false); if (placement === "MID_ROLL") midDone = true;
      }
    } catch (_) { status.textContent = root.dataset.unavailable; }
    finally { busy = false; active = null; if (!disposed) resume(); }
  }
  async function rotate() {
    if (!context || bannerBusy || document.hidden || disposed) return;
    bannerBusy = true;
    try {
      const ad = await select("BANNER", bannerId);
      if (!ad) return;
      bannerId = ad.id; await presentation(ad, banner, true);
      if (!disposed) setTimeout(rotate, 250);
    } catch (_) { banner.hidden = true; }
    finally { bannerBusy = false; }
  }
  const original = adapter(originalElement, {
    play: () => { if (busy) original.pause(); },
    timeupdate: state => {
      if (begun && context && state.playing && !busy && !midDone && !postDone && state.position >= nextMid) {
        nextMid = Math.floor(state.position) + 10; interrupt("MID_ROLL");
      }
    },
    ended: () => { if (begun && context && !busy && !postDone) { postDone = true; interrupt("POST_ROLL"); } }
  });
  // A user gesture starts selection. No automatic original playback behind an ad.
  originalBox.classList.add("ad-original-paused");
  start.addEventListener("click", async () => {
    start.hidden = true;
    if (begun) { resume(); return; }
    begun = true; status.textContent = root.dataset.wait;
    try {
      const data = await api({action: "bootstrap", video: root.dataset.video});
      context = data.context;
      if (data.position > 0) original.seek(data.position / 1000);
      await interrupt("PRE_ROLL"); rotate();
      status.textContent = "";
    } catch (_) { status.textContent = root.dataset.unavailable; resume(); }
  });
  document.addEventListener("visibilitychange", () => { if (!document.hidden && !bannerBusy) rotate(); });
  window.addEventListener("pageshow", event => {
    // Back/forward cache restores a page whose media listeners were cleaned up.
    // Reload to reauthorize playback and reuse the server's existing slots.
    if (event.persisted) window.location.reload();
  });
  window.addEventListener("pagehide", () => {
    disposed = true; cleanups.forEach(fn => fn()); aborters.forEach(abort => abort.abort()); original.destroy();
  }, {once: true});
}());
