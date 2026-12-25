const $ = (id) => document.getElementById(id);
const REFRESH_MS = 15000;
const VIEWS = ["accueil", "modules", "shameless", "commandes", "journal", "reglages", "serveur"];
const DAYS = 14;
const LEVELS = { INFO: "", WARNING: "Alerte", ERROR: "Erreur", CRITICAL: "Erreur" };
const GROUPS = { santa: "Secret Santa", troll: "Troll" };
const GROUP_ICONS = { "Secret Santa": "gift", Troll: "laugh" };
let state = null;
let noticeTimer;

// Toujours du texte, jamais du HTML : noms, pseudos et logs viennent de l'extérieur
function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

// Les icônes sont les <symbol> en tête de index.html
function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `#i-${name}`);
  svg.setAttribute("aria-hidden", "true");
  svg.append(use);
  return svg;
}

// Les graphiques s'animent à l'arrivée sur une page, pas à chaque actualisation
let entranceTimer;
function playEntrance() {
  clearTimeout(entranceTimer);
  document.body.classList.add("enter");
  entranceTimer = setTimeout(() => document.body.classList.remove("enter"), 1200);
}

function notify(message, bad = false) {
  clearTimeout(noticeTimer);
  $("notice").textContent = message;
  $("notice").className = bad ? "bad" : "";
  $("notice").hidden = false;
  if (!bad) noticeTimer = setTimeout(() => { $("notice").hidden = true; }, 3500);
}

async function call(method, path, body) {
  const response = await fetch(`/admin${path}`, {
    method,
    headers: { "X-Uchuu": "1", ...(body && { "Content-Type": "application/json" }) },
    body: body && JSON.stringify(body),
  }).catch(() => { throw new Error("Le bot ne répond pas. Vérifie qu'il tourne."); });
  if (response.ok) return response.status === 204 ? null : response.json();
  if (response.status === 401) location.reload();
  if (response.status === 503) throw new Error("Le bot démarre, réessaie dans un instant.");
  const { detail } = await response.json().catch(() => ({}));
  throw new Error(typeof detail === "string" ? detail : `Demande refusée (${response.status}).`);
}

async function refresh() {
  try {
    const first = !state;
    state = await call("GET", "/api/state");
    if (first) playEntrance();
    if ($("notice").className === "bad") $("notice").hidden = true;
    render();
  } catch (error) {
    $("status").className = "offline";
    $("status").textContent = "Injoignable";
    notify(error.message, true);
  }
}

// Recharge toujours l'état ensuite : un interrupteur refusé reprend sa vraie position
async function act(control, done, method, path, body) {
  control.disabled = true;
  let failure;
  try {
    await call(method, path, body);
  } catch (error) {
    failure = error;
  }
  await refresh();
  control.disabled = false;
  notify(failure ? failure.message : done, Boolean(failure));
  return !failure;
}

const picture = (url, name) => (url ? el("img", { src: url, alt: "" }) : name[0].toUpperCase());

/* Accueil */

const TINTS = ["#4f46e5", "#0f766e", "#b4460f", "#be185d", "#1d6fa5"];
const DAY_SECONDS = 86400;

function fact(name, value) {
  return el("div", {}, el("dt", { textContent: name }), el("dd", { textContent: value }));
}

// Couleur stable par serveur, tirée des derniers chiffres de son ID
const tint = (guild) => TINTS[Number(guild.id.slice(-4)) % TINTS.length];

function guildIcon(guild) {
  const icon = el("span", { className: "icon", ariaHidden: "true" }, picture(guild.icon, guild.name));
  if (!guild.icon) icon.style.background = tint(guild);
  return icon;
}

const members = (n) => `${n.toLocaleString("fr-FR")} membre${n > 1 ? "s" : ""}`;

function voiceCount(guild) {
  if (!guild.in_voice) return "";
  const label = `${guild.in_voice} en vocal`;
  return el("span", { className: "voice-count", title: label },
    el("span", { ariaHidden: "true", textContent: guild.in_voice }), el("span", { className: "sr-only", textContent: label }));
}

const guildLink = (guild) => el("li", {}, el("a", { href: `#serveur/${guild.id}` },
  guildIcon(guild), el("span", { className: "grow", textContent: guild.name }), voiceCount(guild)));

function santaMeter({ year, sent, total }) {
  return el("div", { className: "meter" },
    `${sent} MP envoyés sur ${total}`,
    el("progress", { value: sent, max: total, ariaLabel: `MP du Secret Santa ${year}` }));
}

function askToLeave(guild, button) {
  $("leave-icon").replaceChildren(guildIcon(guild));
  $("leave-title").textContent = `Quitter ${guild.name} ?`;
  $("leave-text").textContent = "Uchuu ne pourra revenir que si quelqu'un le réinvite."
    + (guild.shameless ? " C'est le serveur Shameless : annonces, votes et clips s'arrêteront." : "");
  $("leave").returnValue = "";
  $("leave").onclose = () => {
    if ($("leave").returnValue !== "leave") return;
    act(button, `Uchuu a quitté ${guild.name}.`, "DELETE", `/api/guilds/${guild.id}`).then((left) => { if (left) location.hash = "accueil"; });
  };
  $("leave").showModal();
}

function renderHome() {
  const { online } = state.bot;
  $("status").className = online ? "online" : "offline";
  $("status").textContent = online ? "En ligne" : "Hors ligne";
  const todo = todoList();
  $("headline").textContent = !online ? "Uchuu est hors ligne"
    : todo.length ? `${todo.length} chose${todo.length > 1 ? "s" : ""} à regarder` : "Tout fonctionne";
  document.querySelector(".hero").dataset.mood = !online ? "bad" : todo.length ? "warn" : "good";
  $("hero-icon").replaceChildren(icon(online && !todo.length ? "check" : "alert"));
  $("todo").replaceChildren(...todo);
  $("todo").hidden = !todo.length;
  $("all-good").hidden = !online || todo.length > 0;
  state.guilds.sort((a, b) => b.members - a.members);
  for (const id of ["guilds", "side-guilds"]) { // l'une sur mobile, l'autre sur ordinateur
    $(id).replaceChildren(...state.guilds.map(guildLink));
    if (!state.guilds.length) $(id).append(el("li", { className: "empty", textContent: "Aucun serveur. Invite le bot depuis Réglages." }));
  }
  markCurrent();
  renderUsage();
}

function todoList() {
  const row = (href, level, title, text) => el("li", {}, el("a", { href, className: level },
    el("span", { className: "grow" }, el("strong", { textContent: title }), el("small", { textContent: text }))));
  const rows = [];
  const recent = state.journal.filter((e) => e.level !== "INFO" && e.at > Date.now() / 1000 - DAY_SECONDS);
  const errors = recent.filter((e) => e.level !== "WARNING");
  if (recent.length) {
    const count = (n, word) => (n ? [`${n} ${word}${n > 1 ? "s" : ""}`] : []);
    const title = [...count(errors.length, "erreur"), ...count(recent.length - errors.length, "alerte")].join(" et ");
    const journal = row("#journal", errors.length ? "bad" : "warn", `${title} depuis 24 h`, (errors[0] ?? recent[0]).text);
    journal.addEventListener("click", () => { $("search").value = ""; $("problems").checked = true; renderJournal(); });
    rows.push(journal);
  }
  for (const guild of state.santa.enabled ? state.guilds : []) {
    const failed = guild.santa ? guild.santa.total - guild.santa.sent : 0;
    if (failed) rows.push(row(`#serveur/${guild.id}`, "warn", `${failed} MP du Secret Santa à relancer`, guild.name));
  }
  return rows;
}

function logLine(entry) {
  const label = LEVELS[entry.level] ?? entry.level;
  return el("li", { className: entry.level },
    el("time", { textContent: new Date(entry.at * 1000).toLocaleTimeString("fr-FR", { timeStyle: "short" }) }),
    el("span", {}, label ? el("b", { textContent: label }) : "", entry.text));
}

function renderUsage() {
  const days = Array.from({ length: DAYS }, (_, i) => {
    const date = new Date();
    date.setHours(12, 0, 0, 0);
    date.setDate(date.getDate() - (DAYS - 1 - i));
    return { date, count: 0 };
  });
  const byDay = new Map(days.map((day) => [day.date.toDateString(), day]));
  const byCommand = new Map();
  for (const use of state.command_uses) {
    const day = byDay.get(new Date(use.at * 1000).toDateString());
    if (!day) continue;
    day.count += use.count;
    byCommand.set(use.command, (byCommand.get(use.command) ?? 0) + use.count);
  }
  const total = days.reduce((sum, day) => sum + day.count, 0);
  const most = Math.max(...days.map((day) => day.count));
  $("usage-title").textContent = total ? `${total.toLocaleString("fr-FR")} commande${total > 1 ? "s" : ""} en ${DAYS} jours` : "Commandes";
  $("usage").classList.toggle("none", !total);
  const short = (date) => date.toLocaleDateString("fr-FR", { day: "numeric", month: "short" });

  $("chart").replaceChildren(total ? el("div", { className: "bars" }, ...days.map((day, i) => {
    const bar = el("span", { className: "bar" });
    bar.style.setProperty("--i", i);
    bar.style.height = `${(day.count / most) * 100}%`;
    const label = `${day.date.toLocaleDateString("fr-FR", { weekday: "long", day: "numeric", month: "long" })} : ${day.count}`;
    const column = el("div", { className: "column", tabIndex: 0, role: "img", ariaLabel: label },
      el("div", { className: "plot" }, bar), el("span", { className: "tip", textContent: label }));
    if (day.count === most && days.findIndex((d) => d.count === most) === i) bar.append(el("b", { textContent: day.count }));
    if (i % 3 === 1) column.append(el("span", { className: "tick", textContent: short(day.date) }));
    return column;
  })) : el("p", { className: "empty", textContent: "Le graphique se remplira dès la prochaine commande utilisée." }));
  $("chart-table").replaceChildren(
    el("tr", {}, el("th", { textContent: "Jour", scope: "col" }), el("th", { textContent: "Commandes", scope: "col" })),
    ...days.map((day) => el("tr", {}, el("td", { textContent: short(day.date) }), el("td", { textContent: day.count }))));

  const top = [...byCommand].sort((a, b) => b[1] - a[1]).slice(0, 5);
  $("top").replaceChildren(...top.map(([command, count]) => {
    const row = el("li", {}, el("code", { textContent: state.prefix + command }), el("b", { textContent: count.toLocaleString("fr-FR") }));
    row.style.setProperty("--share", `${(count / top[0][1]) * 100}%`);
    return row;
  }));
}

/* Page d'un serveur */

const openGuild = () => state?.guilds.find((g) => location.hash === `#serveur/${g.id}`);

function renderGuildHead(guild) {
  // Reconstruit seulement si quelque chose change : la bannière clignoterait à chaque actualisation
  const key = JSON.stringify([guild.id, guild.name, guild.icon, guild.members]);
  if ($("guild-head").dataset.key === key) return;
  $("guild-head").dataset.key = key;
  const leave = el("button", { type: "button", className: "btn danger", textContent: "Quitter ce serveur" });
  leave.addEventListener("click", () => askToLeave(guild, leave));
  const joined = guild.joined_at && new Date(guild.joined_at * 1000).toLocaleDateString("fr-FR", { dateStyle: "long" });
  const banner = guild.icon ? el("img", { className: "banner", src: guild.icon, alt: "" }) : el("div", { className: "banner" });
  if (!guild.icon) banner.style.background = tint(guild);
  $("guild-head").replaceChildren(banner, el("div", { className: "title" }, guildIcon(guild),
    el("div", { className: "grow" }, el("h1", { textContent: guild.name }),
      el("p", { className: "muted", textContent: members(guild.members) + (joined ? `, Uchuu y est depuis le ${joined}` : "") })), leave));
}

async function renderGuild() {
  if (document.body.dataset.view !== "serveur" || !state) return;
  const guild = openGuild();
  if (!guild) { location.hash = "accueil"; return; }
  renderGuildHead(guild);

  let details;
  try {
    details = await call("GET", `/api/guilds/${guild.id}`);
  } catch (error) {
    return notify(error.message, true);
  }
  if (openGuild()?.id !== guild.id) return; // page changée pendant la requête

  $("voice").replaceChildren(...details.voice.map((channel) => el("div", { className: "channel" },
    el("h3", { textContent: channel.name }),
    el("ul", {}, ...channel.members.map((m) => el("li", {}, el("img", { src: m.avatar, alt: "" }), m.name))))));
  if (!details.voice.length) $("voice").append(el("p", { className: "empty", textContent: "Personne en vocal en ce moment." }));

  // Ne touche à la liste que si elle change : le choix en cours serait perdu
  const key = JSON.stringify([guild.id, details.channels]);
  if ($("message-channel").dataset.key !== key) {
    if ($("message-form").dataset.guild !== guild.id) $("message-form").reset();
    const chosen = $("message-channel").value;
    $("message-form").dataset.guild = guild.id;
    $("message-channel").dataset.key = key;
    $("message-channel").replaceChildren(...details.channels.map((c) => el("option", { value: c.id, textContent: `#${c.name}` })));
    if (details.channels.some((c) => c.id === chosen)) $("message-channel").value = chosen;
  }
  renderSanta(guild, details.santa);
}

function renderSanta(guild, santa) {
  const card = $("guild-santa");
  card.hidden = !guild.santa;
  if (!guild.santa) return;
  const missing = santa.participants.filter((p) => !p.sent);
  const nodes = [el("h2", {}, icon("gift"), `Secret Santa ${guild.santa.year}`), santaMeter(guild.santa)];
  if (missing.length) {
    const retry = el("button", { type: "button", className: "btn", disabled: santa.sending,
      textContent: santa.sending ? "Envoi en cours…" : `Relancer ${missing.length > 1 ? `les ${missing.length} MP` : "le MP"} en échec` });
    retry.addEventListener("click", () => act(retry, "Relance lancée.", "POST", `/api/guilds/${guild.id}/santa/retry`));
    nodes.push(el("p", {}, "Pas encore reçu : ", el("strong", { textContent: missing.map((p) => p.name).join(", ") })), retry);
  }
  nodes.push(el("details", {}, el("summary", { textContent: `Voir les ${santa.participants.length} participants` }),
    el("p", { className: "muted", textContent: santa.participants.map((p) => p.name).join(", ") })));
  const wasOpen = card.querySelector("details")?.open;
  card.replaceChildren(...nodes);
  card.querySelector("details").open = Boolean(wasOpen);
}

/* Page Shameless */

// Interrupteur, titre, description, puis les salons : [réglage, libellé, type, choix vide]
const FEATURES = [
  ["moves_enabled", "Déplacements vocaux", "Place chaque joueur dans le vocal de son équipe.",
    [["team1_voice_id", "Équipe A", "voice"], ["team2_voice_id", "Équipe B", "voice"]]],
  ["links_enabled", "Liens de draft", "En MP aux Capitaines, et dans un salon pour les spectateurs.",
    [["spectator_channel_id", "Salon du lien spectateur", "text", "Le même que les annonces"]]],
  ["announces_enabled", "Annonces et récaps", "Annonce la Série, puis le récap de chaque game.",
    [["announce_channel_id", "Salon", "text"]]],
  ["votes_enabled", "Votes MVP / GROSSE MERDE", "Ouvre le vote à la fin de chaque game.",
    [["vote_channel_id", "Salon", "text"]]],
  ["pronostics_enabled", "Pronostics", "Fait pronostiquer les spectateurs avant chaque game.",
    [["pronostics_channel_id", "Salon", "text"]]],
  ["clips_enabled", "Clips", "Envoie sur Shameless les vidéos postées dans le salon.",
    [["clips_channel_id", "Salon", "text"]]],
];

function fillSelect(select, items, value, empty, lost) {
  select.replaceChildren(el("option", { value: "", textContent: empty }),
    ...items.map((item) => el("option", { value: item.id, textContent: item.name })));
  // Supprimé sur Discord : le montrer plutôt que d'afficher « Aucun »
  if (value && !items.some((item) => item.id === value)) select.append(el("option", { value, textContent: lost }));
  select.value = value ?? "";
}

function fillChannels(guilds, settings) {
  const guild = guilds.find((g) => g.id === $("shameless-guild").value);
  for (const [, , , channels] of FEATURES) {
    for (const [name, , kind, empty] of channels) {
      const items = (guild?.[kind] ?? []).map((c) => ({ id: c.id, name: kind === "text" ? `#${c.name}` : c.name }));
      fillSelect($("shameless-form").elements[name], items, settings[name], empty ?? "Aucun", "Salon introuvable");
    }
  }
}

function renderShamelessForm({ guilds, settings }) {
  // Ni pendant une saisie, ni sans changement : le choix en cours serait perdu
  const form = $("shameless-form");
  const key = JSON.stringify([guilds, settings]);
  if (form.dataset.dirty || form.dataset.key === key) return;
  form.dataset.key = key;
  fillSelect($("shameless-guild"), guilds, settings.guild_id, "Aucun", "Serveur introuvable");
  $("shameless-guild").onchange = () => fillChannels(guilds, {});
  $("shameless-features").replaceChildren(...FEATURES.map(([toggle, title, text, channels]) => el("li", {},
    el("label", { className: "module" }, el("span", {}, el("strong", { textContent: title }), text),
      el("input", { type: "checkbox", role: "switch", name: toggle, checked: settings[toggle] })),
    el("div", { className: "pair" },
      ...channels.map(([name, label]) => el("label", {}, label, el("select", { name })))))));
  fillChannels(guilds, settings);
}

function renderShamelessHealth({ discord, guild, api, features }) {
  const row = (name, ok, text, label) => el("li", {},
    el("div", {}, name, text ? el("small", { textContent: text }) : ""),
    el("span", { className: ok ? "badge on" : ok === null ? "badge" : "badge bad", textContent: label ?? (ok ? "OK" : "À régler") }));
  $("shameless-health").replaceChildren(
    row("Discord", discord.connected, guild ? `Serveur ${guild.name}` : discord.connected ? "Aucun serveur" : "Pas connecté"),
    row("Shameless", api.ok, api.error),
    ...features.map((f) => (f.enabled ? row(f.label, f.ok, f.problem ?? (f.channel && f.key !== "moves" ? `#${f.channel.name}` : "")) : row(f.label, null, "", "Coupé"))));
}

// Nom du test, titre, description, bouton, puis les choix : [champ, libellé, liste, choix vide]
const PERSON = ["user_id", "Personne", "people", "Choisir…"];
const TEXT_CHANNEL = ["channel_id", "Salon", "text", "Choisir…"];
const TESTS = [
  ["vote", "Vote", "Un vrai bulletin avec dix faux joueurs. « Clore maintenant », dans Discord, montre le résultat.", "Poster", [TEXT_CHANNEL]],
  ["pronostics", "Pronostics", "Un bulletin. « Voir les bonnes réponses », dans Discord, montre qui a trouvé.", "Poster", [TEXT_CHANNEL]],
  ["annonce", "Annonce et récap", "L'annonce d'une Série, puis le récap d'une game.", "Poster", [TEXT_CHANNEL]],
  ["spectateur", "Lien spectateur", "Le message qui donne le lien de la draft.", "Poster", [TEXT_CHANNEL]],
  ["capitaine", "Lien capitaine", "Le MP reçu par un Capitaine, ou ce qui se passe quand il ne peut pas partir.", "Envoyer",
    [["mode", "Cas", "cases", null], PERSON]],
  ["deplacement", "Déplacement", "Déplace une seule personne, déjà en vocal.", "Déplacer",
    [PERSON, ["channel_id", "Vers", "voice", "Choisir…"]]],
  ["vocal", "Joueurs en vocal", "Le salon que le bot choisirait et qui s'y trouve. Personne ne bouge.", "Regarder", []],
  ["clips", "Clips", "Le bot dit si la prochaine vidéo du salon serait acceptée, sans l'envoyer.", "Attendre une vidéo", [TEXT_CHANNEL]],
  ["permissions", "Permissions", "Ce qui manque au bot, salon par salon.", "Vérifier", [["channel_id", "Salon", "all", "Tous les salons"]]],
  ["connexion", "Connexion", "Uchuu appelle Shameless, et dit quand Shameless l'a appelé.", "Vérifier", []],
];
const CASES = [
  { id: "envoyer", name: "Envoyer le MP" },
  { id: "compte_non_lie", name: "Compte non lié (simulé)" },
  { id: "dm_ferme", name: "MP fermés (simulés)" },
];

function testForm([name, title, text, button, fields]) {
  const result = el("p", { className: "result", role: "status" });
  const selects = fields.map(([field, label, list, empty]) => {
    const select = el("select", { name: field, required: empty === "Choisir…" });
    Object.assign(select.dataset, { list, empty: empty ?? "" });
    if (list === "cases") select.append(...CASES.map((c) => el("option", { value: c.id, textContent: c.name })));
    return el("label", {}, label, select);
  });
  const form = el("form", { ariaLabel: title }, el("div", {}, el("h3", { textContent: title }), el("p", { className: "muted", textContent: text })),
    el("div", { className: "choices" }, ...selects, el("button", { className: "btn", textContent: button })), result);
  // Un cas simulé ne concerne personne
  form.elements.mode?.addEventListener("change", ({ target }) => {
    form.elements.user_id.disabled = target.value !== "envoyer";
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const body = Object.fromEntries([...new FormData(form)].filter(([, value]) => value));
    if ($("test-guild").value) body.guild_id = $("test-guild").value;
    event.submitter.disabled = true;
    result.className = "result";
    result.textContent = "En cours…";
    try {
      result.textContent = (await call("POST", `/api/shameless/tests/${name}`, body)).text;
      result.className = "result good";
    } catch (error) {
      result.textContent = error.message;
      result.className = "result bad";
    }
    event.submitter.disabled = false;
  });
  return el("li", {}, form);
}

async function fillTests(guilds) {
  const guild = guilds.find((g) => g.id === $("test-guild").value);
  const named = (items, prefix = "") => (items ?? []).map((c) => ({ id: c.id, name: prefix + c.name }));
  const lists = { text: named(guild?.text, "#"), voice: named(guild?.voice), people: [] };
  lists.all = [...lists.text, ...lists.voice];
  if (guild) lists.people = await call("GET", `/api/shameless/members/${guild.id}`);
  if ($("test-guild").value !== (guild?.id ?? "")) return; // serveur changé pendant la requête
  document.querySelectorAll("#tests select").forEach((select) => {
    const items = lists[select.dataset.list];
    // Le choix en cours reste, s'il existe encore
    if (items) fillSelect(select, items, items.some((i) => i.id === select.value) ? select.value : "", select.dataset.empty);
  });
}

function renderTests({ guilds, settings }) {
  const list = $("tests");
  const key = JSON.stringify(guilds);
  if (list.dataset.key === key) return;
  const chosen = list.dataset.key ? $("test-guild").value : settings.guild_id;
  list.dataset.key = key;
  if (!list.children.length) list.append(...TESTS.map(testForm));
  fillSelect($("test-guild"), guilds, guilds.some((g) => g.id === chosen) ? chosen : "", "Choisir…");
  const fill = () => fillTests(guilds).catch((error) => notify(error.message, true));
  $("test-guild").onchange = () => {
    document.querySelectorAll("#tests .result").forEach((result) => { result.textContent = ""; });
    fill();
  };
  fill();
}

async function renderShameless() {
  if (document.body.dataset.view !== "shameless") return;
  try {
    const page = await call("GET", "/api/shameless");
    $("link-badge").className = page.linked ? "badge on" : "badge";
    $("link-badge").textContent = page.linked ? "Lié" : "Pas lié";
    $("link-text").textContent = page.linked
      ? `Uchuu parle avec ${page.web_url ?? "Shameless"}. Un nouveau code remplace cette liaison.`
      : "Crée un code dans Shameless, Admin > Bot, puis colle-le ici. Il est valable 10 minutes.";
    renderShamelessForm(page);
    renderTests(page);
    renderShamelessHealth(await call("GET", "/api/shameless/health"));
  } catch (error) {
    notify(error.message, true);
  }
}

/* Autres pages */

function renderModules() {
  document.querySelectorAll("[data-toggle]").forEach((input) => { input.checked = state[input.dataset.toggle].enabled; });
  $("targets").replaceChildren(...state.troll.targets.map((target) => {
    const remove = el("button", { type: "button", className: "btn", textContent: "Retirer", ariaLabel: `Retirer ${target.name}` });
    remove.addEventListener("click", () => act(remove, `${target.name} n'est plus une target.`, "DELETE", `/api/targets/${target.id}`));
    const avatar = el("span", { className: "icon", ariaHidden: "true" }, picture(target.avatar, target.name));
    return el("li", {}, avatar, el("div", {}, target.name, el("small", { textContent: target.id })), remove);
  }));
  if (!state.troll.targets.length) $("targets").append(el("li", { textContent: "Aucune target. Ajoute quelqu'un avec son ID Discord." }));
}

function renderSettings() {
  const { started_at, latency_ms, status, invite } = state.bot;
  if (document.activeElement !== $("prefix")) $("prefix").value = state.prefix;
  if (document.activeElement !== $("bot-status")) $("bot-status").value = status;
  $("invite").href = invite ?? "https://discord.com/developers/applications";
  $("health").replaceChildren(
    fact("Latence", latency_ms === null ? "Inconnue" : `${latency_ms} ms`),
    fact("Démarré le", new Date(started_at * 1000).toLocaleString("fr-FR", { dateStyle: "long", timeStyle: "short" })));
}

function renderCommands() {
  const { prefix } = state;
  // Le texte d'aide met les commandes entre `accents graves`
  const help = (text) => text.split("`").map((part, i) => (i % 2 ? el("code", { textContent: part }) : part));
  const groups = Map.groupBy(state.commands, (c) => GROUPS[c.name.split(" ")[0]] ?? "Général");
  $("commands").replaceChildren(...[...groups].map(([title, commands]) => el("section", { className: "card" },
    el("h2", {}, icon(GROUP_ICONS[title] ?? "terminal"), title),
    el("dl", {}, ...commands.map((command) => el("div", {},
      el("dt", {}, el("code", { textContent: prefix + command.name }), el("span", { textContent: command.usage ? ` ${command.usage}` : "" })),
      el("dd", {}, ...help(command.help))))))));
}

function renderJournal() {
  const search = $("search").value.trim().toLowerCase();
  const entries = state.journal.filter((e) => (!$("problems").checked || e.level !== "INFO") && e.text.toLowerCase().includes(search));
  const days = Map.groupBy(entries, (e) => new Date(e.at * 1000).toLocaleDateString("fr-FR", { weekday: "long", day: "numeric", month: "long" }));
  $("entries").replaceChildren(...[...days].map(([day, lines]) => el("section", { className: "card" },
    el("h2", { textContent: day[0].toUpperCase() + day.slice(1) }),
    el("ul", { className: "log" }, ...lines.map(logLine)))));
  if (!entries.length) $("entries").append(el("p", { className: "empty", textContent: search ? "Aucune ligne ne correspond." : "Rien à signaler." }));
}

function render() {
  renderHome();
  renderModules();
  renderCommands();
  renderJournal();
  renderSettings();
  renderGuild();
  renderShameless();
}

function markCurrent() {
  const here = location.hash || "#accueil";
  document.querySelectorAll("aside a").forEach((link) => {
    if (link.hash === here) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  // La pastille glisse d'une page à l'autre
  const current = document.querySelector("nav a[aria-current]");
  $("marker").hidden = !current;
  if (current) $("marker").style.transform = `translateY(${current.offsetTop}px)`;
}

function route() {
  const view = VIEWS.find((name) => name === location.hash.slice(1).split("/")[0]) ?? "accueil";
  document.body.dataset.view = view;
  markCurrent();
  scrollTo(0, 0);
  renderGuild();
  renderShameless();
  playEntrance();
}

document.querySelectorAll("[data-toggle]").forEach((input) => input.addEventListener("change", () => {
  const name = input.dataset.toggle === "troll" ? "Mode troll" : "Secret Santa";
  act(input, `${name} ${input.checked ? "activé" : "coupé"}.`, "PUT", `/api/${input.dataset.toggle}`, { enabled: input.checked });
}));
$("prefix-form").addEventListener("submit", (event) => {
  event.preventDefault();
  act(event.submitter, "Préfixe enregistré.", "PUT", "/api/prefix", { prefix: $("prefix").value });
});
$("status-form").addEventListener("submit", (event) => {
  event.preventDefault();
  act(event.submitter, "Statut enregistré.", "PUT", "/api/status", { status: $("bot-status").value });
});
$("message-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const body = { channel_id: $("message-channel").value, content: $("message-content").value };
  if (await act(event.submitter, "Message envoyé.", "POST", `/api/guilds/${event.target.dataset.guild}/messages`, body)) $("message-content").value = "";
});
$("link-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  // L'adresse vue par le navigateur : derrière le proxy, le bot ne connaît pas la sienne
  const body = { code: $("link-code").value, bot_url: location.origin };
  if (await act(event.submitter, "Uchuu est lié à Shameless.", "POST", "/api/shameless/liaison", body)) event.target.reset();
});
$("shameless-form").addEventListener("change", (event) => { event.currentTarget.dataset.dirty = "1"; });
$("shameless-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  const body = { guild_id: $("shameless-guild").value || null };
  for (const [toggle, , , channels] of FEATURES) {
    body[toggle] = form.elements[toggle].checked;
    for (const [name] of channels) body[name] = form.elements[name].value || null;
  }
  if (!await act(event.submitter, "Réglages enregistrés.", "PUT", "/api/shameless", body)) return;
  delete form.dataset.dirty;
  renderShameless();
});
$("search").addEventListener("input", () => state && renderJournal());
$("target-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  // ID envoyé en texte : un nombre JavaScript perdrait les derniers chiffres
  const body = { user_id: $("target-id").value, name: $("target-name").value };
  if (await act(event.submitter, "Target ajoutée.", "POST", "/api/targets", body)) event.target.reset();
});
$("problems").addEventListener("change", () => state && renderJournal());
$("logout").addEventListener("click", () => call("POST", "/logout").then(() => location.reload(), (error) => notify(error.message, true)));
addEventListener("hashchange", route);

route();
refresh();
setInterval(() => document.hidden || refresh(), REFRESH_MS);
