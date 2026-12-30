"use strict";

const $ = (id) => document.getElementById(id);
const clock = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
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
  text("now-tracks", now && !now.off_air ? trackText(now) : "");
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
        (library.broken ? `; ${library.broken} of the files cannot be read (see “Station” below).` : "."));
  showProgress();

  showHealth();
  update($("programme"), status.programme.map((item, index) => programmeRow(item, index === 0 && now)));
}

/** Replace the rows of a list only if they differ, so that a selection in it survives. */
function update(list, rows) {
  const changed = rows.length !== list.children.length ||
    rows.some((row, index) => !row.isEqualNode(list.children[index]));
  if (changed) list.replaceChildren(...rows);
}

function timedRow(seconds, label, content) {
  const row = document.createElement("li");
  const start = document.createElement("time");
  start.dateTime = new Date(seconds * 1000).toISOString();
  start.textContent = label;
  const name = document.createElement("span");
  name.textContent = content;
  row.append(start, " ", name); // the space is for copied text
  return row;
}

function programmeRow(item, current) {
  const row = timedRow(item.start, time(item.start), [item.show, episodeText(item)].filter(Boolean).join(" | "));
  if (current) row.setAttribute("aria-current", "true");
  return row;
}

function duration(seconds) {
  const minutes = Math.floor(seconds / 60);
  const hours = Math.floor(minutes / 60);
  if (hours >= 48) return `${Math.floor(hours / 24)} days`;
  return hours ? `${hours} h ${minutes % 60} min` : `${minutes} min`;
}

function showHealth() {
  const { ffmpeg, started, time: now } = status;
  const parts = [`Running for ${duration(now - started)}.`];
  parts.push(ffmpeg.running
    ? `Picture: ${ffmpeg.width}×${ffmpeg.height}${ffmpeg.lowered ? ", lowered because the computer could not keep up" : ""}.`
    : "Nobody is watching, so nothing is being encoded.");
  if (ffmpeg.ahead !== null) parts.push(`${Math.max(0, ffmpeg.ahead).toFixed(0)} seconds are ready in advance.`);
  text("health", parts.join(" "));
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

// --- the rest of the guide and the events: seldom different, so asked for less often ---

const dayName = new Intl.DateTimeFormat(undefined, { weekday: "long", day: "numeric", month: "long" });
const moment = new Intl.DateTimeFormat(undefined, { weekday: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });

async function get(path) {
  const response = await fetch(path, { cache: "no-store" });
  if (!response.ok) throw new Error(response.status);
  return response.json();
}

function showDays(programme) {
  const shown = status.programme.at(-1)?.start ?? 0;
  const days = Map.groupBy
    ? Map.groupBy(programme.filter((item) => item.start > shown + 1), (item) => dayName.format(item.start * 1000))
    : programme.filter((item) => item.start > shown + 1).reduce((map, item) => {
      const day = dayName.format(item.start * 1000);
      return map.set(day, [...(map.get(day) ?? []), item]);
    }, new Map());
  const existing = new Map([...$("days").children].map((details) => [details.dataset.day, details]));
  for (const [day, details] of existing) if (!days.has(day)) details.remove();
  for (const [day, items] of days) {
    let details = existing.get(day);
    if (!details) {
      details = document.createElement("details");
      details.dataset.day = day;
      const summary = document.createElement("summary");
      summary.textContent = day;
      details.append(summary, document.createElement("ol"));
      $("days").append(details);
    }
    update(details.lastElementChild, items.map((item) => programmeRow(item, false)));
  }
}

function showEvents({ events, broken }) {
  $("no-events").hidden = events.length > 0;
  update($("events"), events.map((event) => {
    const times = event.count > 1 ? ` (${event.count} times)` : "";
    const row = timedRow(event.time, moment.format(event.time * 1000), event.text + times);
    if (event.warning) row.className = "warning";
    return row;
  }));
  $("broken").hidden = !broken.length;
  text("broken-title", `Episodes that cannot be played (${status.library.broken ?? broken.length})`);
  update($("broken-list"), broken.map((item) => {
    const row = document.createElement("li");
    const pad = (value) => String(value).padStart(2, "0");
    const number = (item.season === null ? "" : `S${pad(item.season)}`) +
      (item.episode === null ? "" : `E${pad(item.episode)}`);
    row.textContent = [item.show, episodeText({ number, title: item.title })].filter(Boolean).join(" | ");
    return row;
  }));
}

async function refreshRest() {
  if (!status) return;
  try {
    const [guide, health, settings] = await Promise.all([get("/api/guide"), get("/api/health"), get("/api/settings")]);
    showDays(guide.programme);
    showEvents(health);
    text("clock", settings.clock);
    if (!edited) showSettings(settings);
  } catch { /* the status line already says that the server does not answer */ }
}

async function keepRestFresh() {
  if (!document.hidden) await refreshRest();
  setTimeout(keepRestFresh, status ? 30000 : 1000);
}

// --- settings ---

let resetting = null; // the show that the dialog asks about
let edited = false; // by the user and not saved yet: then the server's values must not replace them
const sameName = (name) => name.normalize("NFC").trim().toLowerCase(); // as the server compares them
let absent = { exclude: [], manual_order: [], rules: [] }; // chosen earlier, for shows that are not in the library now
const PRIME_TIMES = [1, 2, 3];

function showSettings({ shows, settings }) {
  const { library, schedule, prime_time: prime, off_air: offAir, logo, banner } = settings;
  const known = new Set(shows.map((show) => sameName(show.name)));
  const missing = (names) => names.filter((name) => !known.has(sameName(name)));
  absent = { exclude: missing(library.exclude), manual_order: missing(schedule.manual_order) };
  absent.rules = schedule.rules.filter((rule) => !known.has(sameName(rule.show)));
  const rules = new Map(schedule.rules.map((rule) => [sameName(rule.show), rule]));
  for (const n of PRIME_TIMES) absent[`shows_${n}`] = missing(prime[`shows_${n}`]);
  const place = new Map(schedule.manual_order.map((name, index) => [sameName(name), index]));
  const rank = (show) => place.get(sameName(show.name)) ?? Infinity;
  const sorted = shows.map((show, index) => [show, index])
    .sort(([a, i], [b, j]) => (rank(a) === rank(b) ? i - j : rank(a) - rank(b)));
  const signature = JSON.stringify([shows, settings]);
  if ($("settings").dataset.shown === signature) return;
  $("settings").dataset.shown = signature;

  $("shows").replaceChildren(...sorted.map(([show]) => showRow(show, primeHours(show, prime), rules.get(sameName(show.name)))));
  $("prime").replaceChildren(...PRIME_TIMES.map((n) => primeTime(n, prime, shows)));
  $("off-air").replaceChildren(...withHours("off-air", "Have hours without programme", "The hours", offAir.hours));
  document.querySelector(`input[name=order][value=${schedule.order}]`).checked = true;
  $("block").value = schedule.block_size;
  $("logo-on").checked = logo.enabled;
  $("corner").value = logo.corner;
  $("banner-on").checked = banner.enabled;
  $("banner-text").value = banner.text;
  showMoving();
  $("settings").hidden = !shows.length;
}

function primeHours(show, prime) {
  return PRIME_TIMES.filter((n) => prime[`hours_${n}`] && prime[`shows_${n}`].some((name) => sameName(name) === sameName(show.name)))
    .map((n) => prime[`hours_${n}`].replace("-", "–")).join(", ");
}

function choice(name, value, checked, ...content) {
  const label = document.createElement("label");
  label.className = "choice";
  const box = document.createElement("input");
  Object.assign(box, { type: "checkbox", name, value, checked });
  const description = document.createElement("span");
  description.append(...content);
  label.append(box, description);
  return label;
}

/** A checkbox and, while it is checked, two times (and more). */
function withHours(name, title, description, hours, ...more) {
  const use = choice(name, "on", Boolean(hours), title);
  const details = document.createElement("fieldset");
  const legend = document.createElement("legend");
  legend.className = "visually-hidden";
  legend.textContent = description;
  const times = document.createElement("p");
  times.className = "field";
  const [from = "", until = ""] = hours.split("-");
  for (const [word, value] of [["From", from], ["Until", until]]) {
    const label = document.createElement("label");
    const input = document.createElement("input");
    Object.assign(input, { type: "time", id: `${name}-${word.toLowerCase()}`, name: `${name}-${word.toLowerCase()}`, value, required: true });
    label.htmlFor = input.id;
    label.textContent = word;
    const pair = document.createElement("span"); // stays on one line on a phone
    pair.append(label, input);
    times.append(pair);
  }
  details.append(legend, times, ...more);
  // Disabled fields are not checked by the browser, so hours that are not used never block Save.
  const follow = () => { details.hidden = details.disabled = !use.firstChild.checked; };
  use.firstChild.addEventListener("change", follow);
  follow();
  return [use, details];
}

function primeTime(n, prime, shows) {
  const group = document.createElement("div");
  group.className = "prime";
  const chosen = new Set(prime[`shows_${n}`].map(sameName));
  const list = document.createElement("div");
  list.className = "prime-shows";
  list.append(...shows.map((show) => choice(`prime-${n}-show`, show.name, chosen.has(sameName(show.name)), show.title)));
  group.append(...withHours(`prime-${n}`, `Prime time ${n}`, `Prime time ${n}: hours and shows`, prime[`hours_${n}`], list));
  return group;
}

/** The two times that are chosen, "" if their checkbox is not. */
function chosenHours(name) {
  return document.querySelector(`input[name=${name}]`).checked ? `${$(`${name}-from`).value}-${$(`${name}-until`).value}` : "";
}

/** The hours without programme; null, after telling why, if they are not an interval. */
function chosenOffAir() {
  const hours = chosenHours("off-air");
  const [from, until] = $("off-air").querySelectorAll("input[type=time]");
  if (hours && from.value === until.value) {
    until.setCustomValidity("Choose a different time for the end");
    until.setAttribute("aria-invalid", "true");
    until.reportValidity();
    return null;
  }
  return { hours };
}

/** What is chosen in the form; null, after telling why, if a prime time has no show. */
function chosenPrimeTimes() {
  const values = {};
  for (const n of PRIME_TIMES) {
    const used = document.querySelector(`input[name=prime-${n}]`).checked;
    const boxes = [...document.querySelectorAll(`input[name=prime-${n}-show]`)];
    const names = [...boxes.filter((box) => box.checked).map((box) => box.value), ...absent[`shows_${n}`]];
    if (used && !names.length && boxes.length) {
      boxes[0].setCustomValidity(`Choose at least one show for prime time ${n}`);
      boxes[0].reportValidity();
      return null;
    }
    values[`hours_${n}`] = chosenHours(`prime-${n}`);
    values[`shows_${n}`] = names;
  }
  return values;
}

/** "2 a day, 20:00–22:00" */
function ruleText(perDay, from, until) {
  return [perDay ? `${perDay} a day` : "", from && until ? `${from}–${until}` : ""].filter(Boolean).join(", ") || "as usual";
}

/** The rules of one show, folded away. */
function timing(show, prime, rule = { per_day: 0, hours: "" }) {
  const details = document.createElement("details");
  details.className = "timing";
  const summary = document.createElement("summary");
  const [from = "", until = ""] = rule.hours.split("-");
  const [count, begin, end] = [
    ["Episodes a day", {
      type: "number", name: "per-day", min: 1, max: 100, step: 1, inputMode: "numeric", placeholder: "as usual",
      value: rule.per_day || "",
    }],
    ["From", { type: "time", name: "from", value: from }],
    ["Until", { type: "time", name: "until", value: until }],
  ].map(([word, properties]) => {
    const label = document.createElement("label");
    const input = Object.assign(document.createElement("input"), properties);
    label.append(`${word} `, input);
    return Object.assign(input, { field: label });
  });
  const clear = document.createElement("button");
  clear.type = "button";
  clear.textContent = "As usual";
  clear.setAttribute("aria-label", `No rules for ${show.title}`);
  const fields = document.createElement("div");
  fields.className = "field";
  fields.setAttribute("role", "group");
  fields.setAttribute("aria-label", `Timing of ${show.title}`);
  fields.append(count.field, begin.field, end.field, clear);
  const note = document.createElement("p");
  note.className = "quiet";
  note.textContent = prime
    ? `This show is in prime time, so it is aired only ${prime}; hours set here do not count.`
    : "No hours means any time of the day. Choose at least one hour: a show waits until the episode before it ends.";
  const follow = () => {
    summary.textContent = `Timing: ${ruleText(Number(count.value), begin.value, end.value)}`;
    begin.required = Boolean(end.value);
    end.required = Boolean(begin.value);
    end.setCustomValidity(begin.value && begin.value === end.value ? "Choose another time than the first one" : "");
  };
  details.addEventListener("input", follow);
  clear.addEventListener("click", () => {
    for (const input of [count, begin, end]) input.value = "";
    count.dispatchEvent(new Event("input", { bubbles: true }));
    count.focus();
  });
  // A wrong value in a closed row could not be pointed at.
  details.addEventListener("invalid", () => { details.open = true; }, true);
  follow();
  details.append(summary, fields, note);
  details.rule = () => ({
    show: show.name, per_day: Number(count.value),
    hours: begin.value && end.value ? `${begin.value}-${end.value}` : "",
  });
  return details;
}

function showRow(show, hours, rule) {
  const row = document.createElement("li");
  const label = document.createElement("label");
  label.className = "choice";
  const box = document.createElement("input");
  box.type = "checkbox";
  box.value = show.name;
  box.checked = show.on_air;
  const amount = document.createElement("span");
  amount.className = "quiet";
  amount.textContent = `${show.episodes} ${show.episodes === 1 ? "episode" : "episodes"}, ${duration(show.seconds)}${hours ? `, only ${hours}` : ""}`;
  const description = document.createElement("span");
  description.append(`${show.title} `, amount);
  label.append(box, description);
  const buttons = [["Up", -1], ["Down", 1]].map(([name, step]) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "move";
    button.textContent = name;
    button.setAttribute("aria-label", `${name}: ${show.title}`);
    button.addEventListener("click", () => {
      const other = step < 0 ? row.previousElementSibling : row.nextElementSibling;
      if (!other) return;
      if (step < 0) other.before(row); else other.after(row);
      button.focus();
      edited = true;
      say("saved", `${show.title} is now number ${[...$("shows").children].indexOf(row) + 1}`);
    });
    return button;
  });
  const reset = document.createElement("button");
  reset.type = "button";
  reset.textContent = "Reset progress";
  reset.setAttribute("aria-label", `Reset progress: ${show.title}`);
  reset.addEventListener("click", () => {
    resetting = show;
    $("reset-show").textContent = show.title;
    $("reset").showModal();
  });
  row.append(label, ...buttons, reset, timing(show, hours, rule));
  return row;
}

function showMoving() {
  $("shows").classList.toggle("movable", document.querySelector("input[name=order]:checked")?.value === "manual");
}

$("settings").addEventListener("input", () => {
  edited = true;
  showMoving();
  for (const box of $("prime").querySelectorAll("input[type=checkbox]")) box.setCustomValidity("");
  for (const input of $("off-air").querySelectorAll("input[type=time]")) {
    input.setCustomValidity("");
    input.removeAttribute("aria-invalid");
  }
});

$("settings").addEventListener("submit", async (event) => {
  event.preventDefault();
  const prime = chosenPrimeTimes();
  const offAir = prime && chosenOffAir();
  if (!offAir) return;
  const boxes = [...$("shows").querySelectorAll("input[type=checkbox]")];
  const rules = [...$("shows").querySelectorAll(".timing")].map((details) => details.rule())
    .filter((rule) => rule.per_day || rule.hours);
  const order = document.querySelector("input[name=order]:checked").value;
  const changes = {
    library: { exclude: [...boxes.filter((box) => !box.checked).map((box) => box.value), ...absent.exclude] },
    schedule: { block_size: Number($("block").value), order, rules: [...rules, ...absent.rules] },
    prime_time: prime,
    off_air: offAir,
    logo: { enabled: $("logo-on").checked, corner: $("corner").value },
    banner: { enabled: $("banner-on").checked, text: $("banner-text").value.trim() },
  };
  if (order === "manual") {
    changes.schedule.manual_order = [...boxes.map((box) => box.value), ...absent.manual_order];
  }
  $("save").disabled = true;
  try {
    const response = await fetch("/api/settings", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(changes),
    });
    const answer = await response.json();
    if (response.ok) {
      edited = false;
      delete $("settings").dataset.shown;
      await refresh();
      await refreshRest();
    }
    say("saved", response.ok ? answer.message : answer.detail);
  } catch {
    say("saved", "The server does not answer; nothing was saved");
  } finally {
    $("save").disabled = false;
  }
});

document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh().then(refreshRest); });
setInterval(showProgress, 1000);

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

async function resetShow(show) {
  try {
    const response = await fetch("/api/reset-show", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ show: show.name }),
    });
    if (!response.ok) throw new Error(response.status);
    say("reset-answer", (await response.json()).message);
    await refresh();
    await refreshRest();
  } catch {
    say("reset-answer", `The progress of ${show.title} was not reset`);
  }
}
async function act(path) {
  try {
    const response = await fetch(path, { method: "POST" });
    if (!response.ok) throw new Error(response.status);
    say("answer", (await response.json()).message);
    await refresh();
    await refreshRest();
  } catch {
    say("answer", "That did not work");
  }
}

$("reset").addEventListener("close", () => {
  const { returnValue } = $("reset");
  $("reset").returnValue = ""; // Escape leaves the previous answer in place
  if (returnValue === "reset") resetShow(resetting);
});
$("next").addEventListener("click", () => act("/api/next"));
$("rescan").addEventListener("click", () => act("/api/rescan"));
$("replan").addEventListener("click", () => act("/api/replan"));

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

keepFresh().then(keepRestFresh);
