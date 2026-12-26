"use strict";

const $ = (id) => document.getElementById(id);
const clock = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });
const time = (seconds) => clock.format(new Date(seconds * 1000));

let status = null;
let serverOffset = 0; // server clock minus browser clock, in seconds

// --- status ---

function text(id, value) {
  if ($(id).textContent !== value) $(id).textContent = value;
}

function episodeText(item) {
  if (!item) return "";
  return [item.number, item.title].filter(Boolean).join(" – ");
}

function trackText(item) {
  const names = (tracks) => tracks.map((track) => track.name).join(", ") || "none";
  return `Audio: ${names(item.audio)}. Subtitles: ${names(item.subtitles)}.`;
}

function showProgress() {
  const item = status?.now;
  if (!item) return;
  const now = Date.now() / 1000 + serverOffset;
  $("progress").value = Math.min(1, Math.max(0, (now - item.start) / (item.end - item.start)));
}

function show() {
  const { channel, now, next, viewers, ffmpeg, library } = status;
  document.title = channel.name;
  text("name", channel.name);
  $("logo").hidden = !channel.logo;
  const watching = viewers.total === 1 ? "1 viewer" : `${viewers.total} viewers`;
  text("state", `${watching} · ${channel.frozen ? "paused" : ffmpeg.running ? "streaming" : "ready"}`);
  text("now-show", now ? now.show : library.scanning ? "Scanning the library…" : "Nothing to air yet");
  text("now-episode", episodeText(now));
  text("now-time", now ? `${time(now.start)}–${time(now.end)}` : "");
  text("now-tracks", now ? trackText(now) : "");
  $("progress").hidden = !now;
  text("next-show", next ? `${time(next.start)} ${next.show}` : "–");
  text("next-episode", episodeText(next));
  text("playlist", channel.playlist);
  text("guide", channel.guide);
  $("frozen").hidden = !channel.frozen;
  text("library", library.scanning
    ? "The library is being scanned…"
    : library.episodes === null
      ? ""
      : `${library.episodes} episodes in ${library.shows} shows` +
        (library.broken ? `; ${library.broken} files cannot be read (see the server log).` : "."));
  showProgress();

  const rows = status.programme.map((item, index) => {
    const row = document.createElement("li");
    if (index === 0 && now) row.setAttribute("aria-current", "true");
    const start = document.createElement("time");
    start.dateTime = new Date(item.start * 1000).toISOString();
    start.textContent = time(item.start);
    const name = document.createElement("span");
    name.textContent = [item.show, episodeText(item)].filter(Boolean).join(" · ");
    row.append(start, name);
    return row;
  });
  const list = $("programme");
  const changed = rows.length !== list.children.length ||
    rows.some((row, index) => !row.isEqualNode(list.children[index]));
  if (changed) list.replaceChildren(...rows);
}

async function refresh() {
  try {
    const response = await fetch("/api/status", { cache: "no-store" });
    if (!response.ok) throw new Error(response.status);
    status = await response.json();
    serverOffset = status.time - Date.now() / 1000;
    show();
  } catch {
    text("state", "The server does not answer");
  }
}

async function keepFresh() {
  if (!document.hidden) await refresh();
  setTimeout(keepFresh, 5000);
}

document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
setInterval(showProgress, 1000);
keepFresh();

// --- messages, copying, actions ---

const timers = new Map();
let lastMessage = "";

function say(id, message) {
  if (message === lastMessage) message += "\u00A0"; // otherwise VoiceOver skips a repeated message
  lastMessage = message;
  clearTimeout(timers.get(id));
  $(id).textContent = "";
  requestAnimationFrame(() => { $(id).textContent = message; });
  timers.set(id, setTimeout(() => { $(id).textContent = ""; }, 5000));
}

// On a local network the page has no HTTPS, so the modern clipboard is not available.
function legacyCopy(value) {
  const focused = document.activeElement;
  const field = document.createElement("textarea");
  field.value = value;
  field.readOnly = true;
  field.className = "offscreen";
  document.body.append(field);
  field.select();
  try {
    return document.execCommand("copy");
  } finally {
    field.remove();
    focused?.focus({ preventScroll: true });
  }
}

$("copy").addEventListener("click", async () => {
  const link = $("playlist").textContent;
  if (!link) return;
  let copied = false;
  try {
    await navigator.clipboard.writeText(link);
    copied = true;
  } catch {
    copied = legacyCopy(link);
  }
  say("copied", copied ? "Copied" : "Copying failed; select the link instead");
});

async function act(path) {
  try {
    const response = await fetch(path, { method: "POST" });
    if (!response.ok) throw new Error(response.status);
    say("answer", (await response.json()).message);
    await refresh();
  } catch {
    say("answer", "That did not work");
  }
}

$("next").addEventListener("click", () => act("/api/next"));
$("rescan").addEventListener("click", () => act("/api/rescan"));

// --- player: loaded and started only on request, because watching starts FFmpeg ---

const video = $("video");
let hls = null;
let retry = 0;

function loadLibrary() {
  if (window.Hls) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = "/static/hls.min.js";
    script.onload = resolve;
    script.onerror = reject;
    document.head.append(script);
  });
}

function fill(select, tracks, selected, none) {
  select.replaceChildren(
    ...(none ? [new Option("Off", "-1", false, selected === -1)] : []),
    ...tracks.map((track, index) => new Option(track.name, String(index), false, selected === index)),
  );
}

function play() {
  const source = `/live/${status.channel.id}.m3u8`;
  text("player-message", "Starting…");
  if (!window.Hls?.isSupported()) { // iPhone: plays HLS by itself, with its own track menu
    video.src = source;
    video.play().catch(() => {});
    return;
  }
  hls?.destroy();
  const wanted = { audio: $("audio").value, subtitles: $("subtitles").value };
  hls = new Hls({ manifestLoadingTimeOut: 30000, levelLoadingTimeOut: 30000 });
  hls.on(Hls.Events.AUDIO_TRACKS_UPDATED, () => {
    if (wanted.audio) hls.audioTrack = Number(wanted.audio);
    fill($("audio"), hls.audioTracks, Math.max(0, hls.audioTrack), false);
    $("choices").hidden = false;
  });
  hls.on(Hls.Events.SUBTITLE_TRACKS_UPDATED, () => {
    hls.subtitleDisplay = true;
    if (wanted.subtitles) hls.subtitleTrack = Number(wanted.subtitles);
    fill($("subtitles"), hls.subtitleTracks, hls.subtitleTrack, true);
  });
  hls.on(Hls.Events.SUBTITLE_TRACK_SWITCH, (event, { id }) => { $("subtitles").value = String(id); });
  hls.on(Hls.Events.AUDIO_TRACK_SWITCHED, (event, { id }) => { $("audio").value = String(id); });
  hls.on(Hls.Events.MANIFEST_PARSED, () => video.play().catch(() => {}));
  hls.on(Hls.Events.ERROR, (event, data) => {
    if (!data.fatal) return;
    // Typically after a long pause: the server gave this viewer up, so open the channel again.
    text("player-message", "Reconnecting…");
    clearTimeout(retry);
    retry = setTimeout(play, 3000);
  });
  hls.loadSource(source);
  hls.attachMedia(video);
}

video.addEventListener("playing", () => text("player-message", ""));
$("audio").addEventListener("change", (event) => { hls.audioTrack = Number(event.target.value); });
$("subtitles").addEventListener("change", (event) => { hls.subtitleTrack = Number(event.target.value); });

$("watch").addEventListener("click", async () => {
  if (!status) return;
  $("watch").hidden = true;
  video.hidden = false;
  try {
    await loadLibrary();
  } catch { /* the browser may still play HLS by itself */ }
  play();
  video.focus();
});
