/* Shared by the Today board (app.js) and the 3PM tab (threes.js): the row of
   game buttons above the table. Load before the page's own script. */
const gEsc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

/* Game filter (Dec 2): a row of game chips in tip-off order above the table;
   tap one to see only that game's players, tap it again (or All) for the
   whole slate. Games already under way are dimmed. Times are Arizona time,
   which never changes for daylight saving (UTC-7). */
const gameKey = (p) => (p.home ? `${p.opp}@${p.team}` : `${p.team}@${p.opp}`);
function tipMinutes(t) {
  const m = /^(\d+):(\d+)\s*(AM|PM)$/i.exec(String(t || "").trim());
  if (!m) return 9999;
  return ((+m[1] % 12) + (m[3].toUpperCase() === "PM" ? 12 : 0)) * 60 + +m[2];
}
function gameList(players, date) {
  const by = new Map();
  for (const p of players) {
    const k = gameKey(p);
    if (!by.has(k)) by.set(k, { key: k, label: k.replace("@", " @ "), time: p.time_et, n: 0 });
    by.get(k).n += 1;
  }
  const now = Date.now();
  return [...by.values()].map((g) => {
    const mins = tipMinutes(g.time);
    const tip = mins < 9999 ? new Date(`${date}T${String(Math.floor(mins / 60)).padStart(2, "0")}:${String(mins % 60).padStart(2, "0")}:00-07:00`) : null;
    return { ...g, mins, started: tip != null && tip.getTime() <= now };
  }).sort((a, b) => a.mins - b.mins || a.label.localeCompare(b.label));
}
function gameChips(games, on, total) {
  if (games.length < 2) return "";
  const chip = (g) => `<button class="gchip ${on === g.key ? "on" : ""}${g.started ? " started" : ""}" data-game="${gEsc(g.key)}">
      <span class="gm">${gEsc(g.label)}</span><span class="gt">${g.started ? "started" : gEsc(g.time || "")}</span></button>`;
  const sel = games.find((g) => g.key === on);
  return `<div class="gchips" role="toolbar" aria-label="Filter by game">
      <button class="gchip ${on ? "" : "on"}" data-game=""><span class="gm">All games</span><span class="gt">${games.length} games</span></button>
      ${games.map(chip).join("")}</div>
    ${sel ? `<div class="gsel">Showing ${gEsc(sel.label)} · ${gEsc(sel.time || "")} · ${sel.n} of ${total} players
      <button class="gclear" data-game="">Show all</button></div>` : ""}`;
}

