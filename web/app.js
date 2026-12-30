const $ = (id) => document.getElementById(id);
const REFRESH_MS = 15000;
const VIEWS = ["accueil", "shameless", "santa", "aid", "troll", "commandes", "journal", "reglages", "serveur"];
const DAYS = 14;
const MB = 1024 * 1024;
const MAX_FILES = 10;
const LEVELS = { INFO: "", WARNING: "Alerte", ERROR: "Erreur", CRITICAL: "Erreur" };
const EXCHANGES = { santa: "Secret Santa", aid: "Secret Aid" };
const GROUPS = { ...EXCHANGES, troll: "Troll" };
const GROUP_ICONS = { "Secret Santa": "gift", "Secret Aid": "moon", Troll: "laugh" };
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
    // Un formulaire avec des fichiers : le navigateur pose lui-même son Content-Type
    headers: { "X-Uchuu": "1", ...(body && !(body instanceof FormData) && { "Content-Type": "application/json" }) },
    body: body instanceof FormData ? body : body && JSON.stringify(body),
  }).catch(() => { throw new Error("Le bot ne répond pas. Vérifie qu'il tourne."); });
  if (response.ok) return response.status === 204 ? null : response.json();
  if (response.status === 401) location.reload();
  if (response.status === 503) throw new Error("Le bot démarre, réessaie dans un instant.");
  const { detail } = await response.json().catch(() => ({}));
  // Refus du proxy devant le bot, sans explication
  if (response.status === 413 && !detail) throw new Error("Fichiers trop lourds pour le serveur du site.");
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

// Demande confirmation ; true si la personne accepte
function ask({ title, text, yes, no = "Annuler", danger = false, picture = "" }) {
  $("ask-icon").replaceChildren(picture);
  $("ask-title").textContent = title;
  $("ask-text").textContent = text;
  $("ask-no").textContent = no;
  $("ask-yes").textContent = yes;
  $("ask-yes").className = danger ? "btn danger" : "btn primary";
  $("ask").returnValue = "";
  $("ask").showModal();
  return new Promise((resolve) => { $("ask").onclose = () => resolve($("ask").returnValue === "yes"); });
}

async function askToLeave(guild, button) {
  const text = "Uchuu ne pourra revenir que si quelqu'un le réinvite."
    + (guild.shameless ? " C'est le serveur Shameless : annonces, votes et clips s'arrêteront." : "");
  if (!await ask({ title: `Quitter ${guild.name} ?`, text, yes: "Quitter le serveur", no: "Rester", danger: true, picture: guildIcon(guild) })) return;
  if (await act(button, `Uchuu a quitté ${guild.name}.`, "DELETE", `/api/guilds/${guild.id}`)) location.hash = "accueil";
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
  for (const [kind, { enabled, late }] of Object.entries(state.exchanges)) {
    for (const { guild, count } of enabled ? late : []) rows.push(row(`#${kind}`, "warn", `${count} MP du ${EXCHANGES[kind]} à relancer`, guild));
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

  $("message-limit").textContent = `${MAX_FILES} fichiers au plus, ${details.file_limit / MB} Mo chacun.`;
  $("message-files").dataset.limit = details.file_limit;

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
}

/* Pages Secret Santa et Secret Aid : le même code, seul le nom change */

const exchangeGuild = {}; // serveur choisi, par échange
const exchangeKind = () => (location.hash.slice(1) in EXCHANGES ? location.hash.slice(1) : null);
const plural = (n, word) => `${n} ${word}${n > 1 ? "s" : ""}`;
const cardTitle = (name, text) => el("h2", {}, icon(name), text);
const field = (label, props, tag = "input") => el("label", {}, label, el(tag, props));
const INFOS = [["budget", "Budget"], ["delivery", "Livraison"], ["date", "Date de la révélation"], ["place", "Lieu"]];
const STATUS = { closed: "Clôturé", cancelled: "Annulé" };
let exchangeTimer;

// Reconstruit seulement si `data` change, et jamais pendant une saisie : elle serait perdue
function keep(node, data, build, owner = "") {
  const key = JSON.stringify(data);
  if (node.dataset.key === key || (node.dataset.dirty && node.dataset.owner === owner)) return;
  delete node.dataset.dirty;
  Object.assign(node.dataset, { key, owner });
  node.replaceChildren(...build());
}

// Liste à cocher, avec une recherche et tout ou rien
function checklist(label, items, checked = () => false, bulk = true) {
  const boxes = items.map((item) => {
    const box = el("input", { type: "checkbox", value: item.id, checked: checked(item) });
    return el("label", {}, box, el("span", {}, item.name, item.note ? el("small", { textContent: item.note }) : ""));
  });
  const count = el("span", { className: "muted" });
  const search = el("input", { type: "search", placeholder: "Chercher", ariaLabel: `Chercher : ${label}` });
  const list = el("div", { className: "checks" }, ...boxes);
  const input = (row) => row.firstChild;
  const all = el("button", { type: "button", className: "btn small", textContent: "Tout" });
  const none = el("button", { type: "button", className: "btn small", textContent: "Aucun" });
  const node = el("fieldset", {}, el("legend", { textContent: label }),
    ...(bulk ? [el("div", { className: "checks-head" }, ...(items.length > 8 ? [search] : []), all, none, count)] : []), list);
  node.values = () => boxes.map(input).filter((box) => box.checked).map((box) => box.value);
  node.set = (ids) => { boxes.forEach((row) => { input(row).checked = ids.includes(input(row).value); }); node.update(); };
  node.update = () => { count.textContent = `${node.values().length} sur ${items.length}`; };
  search.addEventListener("input", () => boxes.forEach((row) => { row.hidden = !row.textContent.toLowerCase().includes(search.value.trim().toLowerCase()); }));
  search.addEventListener("keydown", (event) => { if (event.key === "Enter") event.preventDefault(); });
  for (const [button, value] of [[all, true], [none, false]]) {
    button.addEventListener("click", () => {
      boxes.filter((row) => !row.hidden).forEach((row) => { input(row).checked = value; });
      list.dispatchEvent(new Event("change", { bubbles: true }));
    });
  }
  node.addEventListener("change", node.update);
  node.update();
  return node;
}

function reportLine({ label, at, total, sent, failed, running }) {
  const when = new Date(at * 1000).toLocaleTimeString("fr-FR", { timeStyle: "short" });
  const text = running ? `Envoi en cours (${label}) : ${sent + failed.length} sur ${total}…`
    : `Dernier envoi à ${when} (${label}) : ${sent} sur ${total} l'ont reçu.`;
  const missed = failed.map((f) => `${f.name} (${f.reason})`).join(", ");
  return el("p", { className: failed.length ? "result bad" : "result" }, text + (missed ? ` Pas reçu : ${missed}.` : ""));
}

function exchangeNow(kind, page, draw) {
  if (!draw) return [cardTitle("gift", "Aucun tirage en cours"), el("p", { className: "muted", textContent: "Commence par poster les inscriptions." })];
  const waiting = draw.people.filter((p) => p.known && !p.sent);
  const unknown = draw.people.filter((p) => !p.known).length;
  const sent = draw.people.filter((p) => p.sent).length;
  const button = (text, className, run) => {
    const node = el("button", { type: "button", className: `btn ${className}`, textContent: text, disabled: page.sending });
    node.addEventListener("click", () => run(node));
    return node;
  };
  const buttons = [
    button("Clôturer", "", async (node) => {
      const text = "À faire une fois les cadeaux échangés. Qui a offert à qui devient visible dans l'historique, sans retour possible.";
      if (await ask({ title: `Clôturer ${draw.name} ?`, text, yes: "Clôturer" })) act(node, "Tirage clôturé.", "POST", `/api/draws/${draw.id}/close`);
    }),
    button("Annuler le tirage", "danger", async (node) => {
      const text = `Les binômes sont effacés. Ceux qui ont déjà reçu un nom (${sent} sur ${draw.people.length}) sont prévenus en MP. Tu pourras ensuite refaire un tirage.`;
      if (await ask({ title: `Annuler ${draw.name} ?`, text, yes: "Annuler le tirage", no: "Garder", danger: true })) act(node, "Tirage annulé.", "POST", `/api/draws/${draw.id}/cancel`);
    }),
  ];
  if (waiting.length) {
    buttons.unshift(button(`Relancer ${plural(waiting.length, "MP")}`, "primary", (node) => act(node, "Relance lancée.", "POST", `/api/draws/${draw.id}/retry`)));
  }
  return [
    el("div", { className: "title" }, cardTitle("gift", draw.name), el("span", { className: "badge on", textContent: "En cours" })),
    el("div", { className: "meter" }, `${sent} sur ${draw.people.length} ont reçu leur tirage`,
      el("progress", { value: sent, max: draw.people.length, ariaLabel: "Tirages reçus" })),
    ...(waiting.length ? [el("p", {}, "Pas encore reçu : ", el("strong", { textContent: waiting.map((p) => p.name).join(", ") }))] : []),
    ...(page.report ? [reportLine(page.report)] : []),
    el("p", { className: "muted", textContent: unknown
      ? `${plural(unknown, "binôme")} que le bot ne connaît pas : pose la question en MP, ou saisis-les ici après la clôture.`
      : "Qui offre à qui est gardé, mais caché jusqu'à la clôture. Même pour toi." }),
    el("details", {}, el("summary", { textContent: `Voir les ${draw.people.length} participants` }),
      el("p", { className: "muted", textContent: draw.people.map((p) => p.name).join(", ") })),
    el("div", { className: "card-foot" }, ...buttons),
  ];
}

function infoFields(draw = {}) {
  return INFOS.map(([name, label]) => field(label, { name, maxLength: 300, value: draw[name] ?? "", autocomplete: "off" }));
}
const infosOf = (form) => Object.fromEntries(["name", ...INFOS.map(([name]) => name)].map((name) => [name, form.elements[name].value]));

function exchangeInfos(draw, url) {
  $("exchange-infos").onsubmit = async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    if (await act(event.submitter, "Infos enregistrées.", "PUT", url, infosOf(form))) delete form.dataset.dirty;
  };
  return [cardTitle("chat", "Infos du cadeau"), field("Nom", { name: "name", required: true, maxLength: 60, value: draw.name, autocomplete: "off" }),
    ...infoFields(draw),
    el("p", { className: "muted", textContent: `Visibles tout de suite avec ${state.prefix}${exchangeKind()} infos. Un MP déjà envoyé ne change pas.` }),
    el("button", { className: "btn primary", textContent: "Enregistrer" })];
}

function exchangeMessage(kind, page, draw) {
  const form = $("exchange-message");
  const unknown = draw.people.filter((p) => !p.known);
  const choice = el("select", { name: "template" }, ...[
    ["libre", "Message personnalisé"], ["rappel", "Rappel, à adapter"], ["infos", "Infos du cadeau"],
    ...(unknown.length ? [["question", "« À qui as-tu offert ? »"]] : []),
  ].map(([value, textContent]) => el("option", { value, textContent })));
  const text = el("textarea", { name: "content", maxLength: 2000, rows: 5, required: true });
  const textField = el("label", {}, "Message", text);
  const preview = el("p", { className: "result" });
  const people = checklist("Pour", draw.people.map((p) => ({ id: p.id, name: p.name })), () => true);
  const send = el("button", { className: "btn primary" });
  const audience = () => (choice.value === "infos" ? draw.people.length : choice.value === "question" ? unknown.length : people.values().length);
  const update = () => {
    const free = choice.value === "libre" || choice.value === "rappel";
    textField.hidden = people.hidden = !free;
    preview.hidden = free;
    text.required = free;
    preview.textContent = choice.value === "infos" ? plainInfos(page)
      : `Un menu avec les ${draw.people.length} noms. Part seulement à ceux dont le bot ignore le binôme : ${unknown.map((p) => p.name).join(", ")}.`;
    send.textContent = `Envoyer à ${plural(audience(), "personne")}`;
    send.disabled = !audience();
  };
  choice.addEventListener("change", () => {
    if (choice.value === "rappel") text.value = `🔔 ${draw.name} : l'échange, c'est ${draw.date || "bientôt"}\nPense à ton cadeau !`;
    if (choice.value === "libre") text.value = "";
  });
  form.onchange = update;
  update();
  form.onsubmit = async (event) => {
    event.preventDefault();
    const template = choice.value === "rappel" ? "libre" : choice.value;
    const shown = template === "libre" ? text.value : preview.textContent;
    if (!await ask({ title: `Envoyer à ${plural(audience(), "personne")} ?`, text: shown, yes: "Envoyer en MP" })) return;
    const body = { template, ...(template === "libre" && { content: text.value, user_ids: people.values() }) };
    if (await act(send, "Envoi lancé.", "POST", `/api/draws/${draw.id}/messages`, body)) {
      delete form.dataset.dirty;
      if (template === "libre") { text.value = ""; choice.value = "libre"; }
    }
    update();
  };
  return [cardTitle("send", "Écrire aux participants"), el("label", {}, "Quoi", choice), textField, preview, people,
    el("p", { className: "muted", textContent: `En MP, de la part du bot. Participants de ${draw.name}.` }), send];
}

const DURATIONS = [[1, "1 heure"], [6, "6 heures"], [12, "12 heures"], [24, "24 heures"], [48, "2 jours"], [72, "3 jours"], [168, "7 jours"]];

const endOf = ({ ends_at }) => new Date(ends_at * 1000).toLocaleString("fr-FR", { weekday: "long", hour: "2-digit", minute: "2-digit" });

function channelAndHours(channels) {
  const channel = el("select", { name: "channel", required: true });
  fillSelect(channel, channels.map((c) => ({ id: c.id, name: `#${c.name}` })), "", "Choisir…");
  return [channel, el("select", { name: "hours" }, ...DURATIONS.map(([value, textContent]) => el("option", { value, textContent, selected: value === 24 })))];
}

// Discord affiche un salon et une durée à la place de ces codes
const plainInfos = (page) => page.infos_preview.replaceAll("**", "").replace(/<#\d+>/g, "le salon du vote")
  .replace(/<t:(\d+):R>/g, (_, at) => endOf({ ends_at: at }));

function exchangeVote(page, draw, channels) {
  const { vote } = page;
  const url = `/api/draws/${draw.id}`;
  const voters = vote && `${vote.voters} sur ${draw.people.length} ont voté`;
  const title = cardTitle("clock", "Vote de la révélation");
  if (vote?.open) {
    const close = el("button", { type: "button", className: "btn primary", textContent: "Fermer maintenant" });
    close.addEventListener("click", async () => {
      const text = vote.leading ? `La date devient « ${vote.leading} » dans les infos du cadeau. Tu les renvoies ensuite.` : "Personne n'a choisi de date : les infos ne changent pas.";
      if (await ask({ title: "Fermer le vote ?", text, yes: "Fermer" })) act(close, "Vote fermé.", "POST", `${url}/vote/close`);
    });
    return [el("div", { className: "title" }, title, el("span", { className: "badge on", textContent: "Ouvert" })),
      el("p", {}, `${voters}. `, ...(vote.leading ? ["En tête : ", el("strong", { textContent: vote.leading })] : [])),
      el("p", { className: "muted", textContent: `Se ferme ${endOf(vote)}. La date choisie ira toute seule dans les infos.` }), close];
  }
  const [channel, hours] = channelAndHours(channels);
  const form = el("form", { className: "fields" },
    field("Dates proposées, une par ligne", { name: "dates", rows: 4, required: true, maxLength: 1100, placeholder: "samedi 2 janvier, 21 h\ndimanche 3 janvier, 15 h" }, "textarea"),
    el("label", {}, "Salon", channel), el("label", {}, "Durée", hours), el("button", { className: "btn primary", textContent: "Poster le vote" }));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const body = { channel_id: channel.value, hours: Number(hours.value), dates: form.elements.dates.value.split("\n") };
    const card = $("exchange-vote");
    delete card.dataset.dirty;
    if (!await act(event.submitter, "Vote posté.", "POST", `${url}/vote`, body)) card.dataset.dirty = "1";
  });
  if (!vote) return [title, el("p", { className: "muted", textContent: "Les participants prennent toutes les dates qui leur vont, et vocal, IRL ou les deux." }), form];
  const resend = el("button", { type: "button", className: "btn primary", textContent: "Renvoyer les infos à tous" });
  resend.addEventListener("click", async () => {
    const text = plainInfos(page);
    if (await ask({ title: `Envoyer à ${plural(draw.people.length, "personne")} ?`, text, yes: "Envoyer en MP" })) act(resend, "Envoi lancé.", "POST", `${url}/messages`, { template: "infos" });
  });
  return [title, el("p", {}, `Fermé, ${voters}. `, ...(vote.leading ? ["Résultat : ", el("strong", { textContent: vote.leading })] : ["Aucune date choisie."])),
    ...(vote.leading ? [resend] : []), el("details", {}, el("summary", { textContent: "Refaire un vote" }), form)];
}

function exchangeSignup(kind, page, guildId, channels) {
  const { signup } = page;
  const url = `/api/exchanges/${kind}/${guildId}/inscription`;
  const count = signup && plural(signup.people.length, "inscrit");
  const names = signup && signup.people.map((p) => p.name).join(", ");
  if (signup?.open) {
    const close = el("button", { type: "button", className: "btn primary", textContent: "Fermer maintenant" });
    close.addEventListener("click", async () => {
      const text = "Plus personne ne pourra s'inscrire ni se retirer. Les inscrits seront cochés pour le tirage, que tu lances quand tu veux.";
      if (await ask({ title: "Fermer les inscriptions ?", text, yes: "Fermer" })) act(close, "Inscriptions fermées.", "POST", `${url}/close`);
    });
    return [el("div", { className: "title" }, cardTitle("people", `Inscriptions : ${signup.name}`), el("span", { className: "badge on", textContent: "Ouvertes" })),
      el("p", {}, el("strong", { textContent: count }), names ? ` : ${names}` : ""),
      el("p", { className: "muted", textContent: `Se ferment ${endOf(signup)}${signup.channel ? `, dans #${signup.channel}` : ""}. Le tirage se fait ensuite, ici.` }), close];
  }
  const [channel, hours] = channelAndHours(channels);
  const form = el("form", { className: "fields" },
    field("Nom", { name: "name", required: true, maxLength: 60, value: page.next_name, autocomplete: "off" }),
    field("Message", { name: "text", maxLength: 500, rows: 3, value: page.signup_text }, "textarea"),
    el("label", {}, "Salon", channel), el("label", {}, "Durée", hours),
    el("button", { className: "btn primary", textContent: "Poster les inscriptions" }));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const body = { name: form.elements.name.value, channel_id: channel.value, hours: Number(hours.value), text: form.elements.text.value };
    const card = $("exchange-signup");
    delete card.dataset.dirty;
    if (!await act(event.submitter, "Message d'inscription posté.", "POST", url, body)) card.dataset.dirty = "1";
  });
  const title = cardTitle("people", "Inscriptions");
  if (!signup) return [title, el("p", { className: "muted", textContent: "Le bot poste un message avec « Je participe » et « Je me retire », puis le ferme tout seul." }), form];
  return [title, el("p", {}, el("strong", { textContent: `Fermées, ${count}` }), names ? ` : ${names}. Ils sont cochés dans le tirage, plus bas.` : "."),
    el("details", {}, el("summary", { textContent: "Poster un nouveau message" }), form)];
}

function exchangeDraw(kind, page, guildId, people) {
  const form = $("exchange-draw");
  const signed = page.signup?.people.map((p) => p.id) ?? [];
  const gone = signed.filter((id) => !people.some((p) => p.id === id)).length;
  const chosen = checklist("Participants", people, (person) => signed.includes(person.id));
  const latest = Object.keys(EXCHANGES).map((key) => page.avoidable.find((d) => d.kind === key && d.guild_id === guildId)?.id); // le dernier de chaque échange, ici
  const avoid = checklist("Ne pas refaire les binômes de", page.avoidable.map((d) => ({ id: d.id, name: d.name,
    note: [d.guild_id === guildId ? "" : `serveur ${d.guild}`, d.known < d.total ? `${d.known} binômes connus sur ${d.total}` : ""].filter(Boolean).join(", ") })),
  (item) => latest.includes(item.id), false);
  const url = el("input", { type: "url", placeholder: "https://discord.com/channels/…", autocomplete: "off" });
  const emoji = el("input", { value: page.emoji, maxLength: 100, autocomplete: "off" });
  const load = el("button", { type: "button", className: "btn", textContent: "Cocher les inscrits" });
  const found = el("p", { className: "result", role: "status" });
  load.addEventListener("click", async () => {
    load.disabled = true;
    try {
      const { ids, skipped } = await call("POST", `/api/exchanges/${kind}/${guildId}/signups`, { message_url: url.value, emoji: emoji.value });
      chosen.set(ids);
      form.dataset.dirty = "1";
      found.className = "result good";
      found.textContent = `${plural(ids.length, "inscrit")} coché${ids.length > 1 ? "s" : ""}.${skipped ? ` ${skipped} ont quitté le serveur.` : ""}`;
    } catch (error) {
      found.className = "result bad";
      found.textContent = error.message;
    }
    load.disabled = false;
  });
  form.onsubmit = async (event) => {
    event.preventDefault();
    const { submitter } = event;
    const ids = chosen.values();
    const text = "Chacun reçoit tout de suite en MP le nom de la personne à qui offrir. Personne ne verra les binômes avant la clôture, toi compris.";
    if (!await ask({ title: `Tirer au sort entre ${plural(ids.length, "personne")} ?`, text, yes: "Tirer au sort" })) return;
    const { name, budget, delivery, date, place } = page.signup ?? infosOf(form);
    const body = { name, budget, delivery, date, place, user_ids: ids, avoid: avoid.values() };
    if (await act(submitter, "Tirage fait, les MP partent.", "POST", `/api/exchanges/${kind}/${guildId}/draws`, body)) delete form.dataset.dirty;
  };
  return [cardTitle("plus", "Nouveau tirage"),
    el("div", { className: "split" },
      el("div", { className: "fields" },
        chosen, ...(gone ? [el("p", { className: "muted", textContent: `${plural(gone, "inscrit")} parti${gone > 1 ? "s" : ""} du serveur.` })] : []),
        el("details", {}, el("summary", { textContent: "J'ai fait mon propre message, avec des réactions" }),
          el("div", { className: "signups" }, el("label", {}, "Lien du message", url), el("label", {}, "Emoji", emoji), load, found))),
      el("div", { className: "fields" },
        ...(page.signup ? [] : [field("Nom", { name: "name", required: true, maxLength: 60, value: page.next_name, autocomplete: "off" }),
        ...infoFields({ budget: "libre, même une chaussette.", delivery: "en main propre ou par la poste.", date: page.reveal })]),
        ...(page.avoidable.length ? [avoid] : []))),
    el("button", { className: "btn primary", textContent: "Tirer au sort" })];
}

function pastDraw(draw, guildId) {
  const date = new Date(draw.created_at * 1000).toLocaleDateString("fr-FR", { dateStyle: "long" });
  const known = draw.people.filter((p) => p.offers).length;
  const facts = [draw.manual ? "Saisi à la main" : `Tiré le ${date}`, ...(draw.guild_id === guildId ? [] : [`serveur ${draw.guild}`]), plural(draw.people.length, "participant")];
  if (draw.status === "closed") facts.push(known < draw.people.length ? `${draw.people.length - known} binômes à compléter` : "binômes complets");
  const node = el("details", { className: "past" }, el("summary", {}, el("strong", { textContent: draw.name }),
    el("span", { className: "muted", textContent: `${STATUS[draw.status]}. ${facts.join(", ")}` })));
  node.dataset.id = draw.id;
  if (draw.status === "cancelled") {
    node.append(el("p", { className: "muted", textContent: draw.people.map((p) => p.name).join(", ") }));
    return node;
  }
  const selects = draw.people.map((person) => {
    const select = el("select", { ariaLabel: `${person.name} a offert à` });
    fillSelect(select, draw.people.filter((p) => p.id !== person.id), person.offers, "Inconnu", "Inconnu");
    select.dataset.giver = person.id;
    return select;
  });
  const save = el("button", { className: "btn primary", textContent: "Enregistrer les binômes" });
  const form = el("form", { className: "fields" }, el("div", { className: "pairs" },
    ...draw.people.map((p, i) => el("label", {}, el("span", {}, el("strong", { textContent: p.name }), " a offert à"), selects[i]))), el("div", { className: "card-foot" }, save));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const pairs = Object.fromEntries(selects.map((s) => [s.dataset.giver, s.value || null]));
    delete $("exchange-history").dataset.dirty;
    if (!await act(save, "Binômes enregistrés.", "PUT", `/api/draws/${draw.id}/pairs`, { pairs })) $("exchange-history").dataset.dirty = "1";
  });
  if (draw.manual) {
    const remove = el("button", { type: "button", className: "btn danger", textContent: "Supprimer" });
    remove.addEventListener("click", async () => {
      if (await ask({ title: `Supprimer ${draw.name} ?`, text: "Ce tirage saisi à la main et ses binômes seront effacés.", yes: "Supprimer", danger: true })) {
        delete $("exchange-history").dataset.dirty;
        act(remove, "Tirage supprimé.", "DELETE", `/api/draws/${draw.id}`);
      }
    });
    save.before(remove);
  }
  node.append(form);
  return node;
}

function exchangeAdd(kind, guildId, people) {
  const form = document.querySelector("#exchange-add form");
  const chosen = checklist("Qui participait ?", people);
  form.onsubmit = async (event) => {
    event.preventDefault();
    const body = { name: form.elements.name.value, user_ids: chosen.values(), manual: true };
    if (!await act(event.submitter, "Tirage ajouté. Complète ses binômes dans l'historique.", "POST", `/api/exchanges/${kind}/${guildId}/draws`, body)) return;
    form.elements.name.value = "";
    chosen.set([]);
    delete form.dataset.dirty;
    $("exchange-add").open = false;
  };
  return [field("Nom", { name: "name", required: true, maxLength: 60, placeholder: `${EXCHANGES[kind]} 2025`, autocomplete: "off" }), chosen,
    el("button", { className: "btn primary", textContent: "Ajouter" })];
}

const EXCHANGE_TESTS = [
  ["inscription", "Inscriptions", "Le message avec ses boutons, qui marchent. « Fermer maintenant », dans Discord, montre la fin.", "Poster", "channel"],
  ["vote", "Vote de la révélation", "Dates, vocal ou IRL, avec un bulletin qui marche. « Fermer maintenant » montre le résultat.", "Poster", "channel"],
  ["tirage", "Tirage", "Le MP avec l'affiche. La personne à qui offrir est inventée.", "Envoyer", "person"],
  ["infos", "Infos du cadeau", "Participants, budget, livraison, date et lieu : ceux du tirage en cours, ou des faux.", "Envoyer", "person"],
  ["rappel", "Rappel", "L'échange approche, pense à ton cadeau.", "Envoyer", "person"],
  ["question", "« À qui as-tu offert ? »", "Le menu répond, mais ne note rien.", "Envoyer", "person"],
  ["annulation", "Annulation", "Ce que reçoivent les participants d'un tirage annulé.", "Envoyer", "person"],
  ["merci", "Remerciement", "Dans un salon. @everyone est écrit, mais personne n'est notifié.", "Poster", "channel"],
  ["blanc", "Tirage à blanc", "Vérifie qu'on peut retirer les mêmes personnes sans refaire un binôme. Aucun MP.", "Vérifier", null],
];

function exchangeTests(kind, guildId, people, channels) {
  const fields = { person: [PERSON], channel: [TEXT_CHANNEL] };
  const forms = EXCHANGE_TESTS.map(([name, title, text, button, needs]) => testForm([name, title, text, button, fields[needs] ?? []],
    `/api/exchanges/${kind}/${guildId}/tests`, () => guildId));
  const root = el("ul", {}, ...forms);
  fillTestSelects(root, { people, text: channels.map((c) => ({ id: c.id, name: `#${c.name}` })) });
  return forms;
}

const historyView = {}; // historique affiché, par échange
const guildMembers = {}; // une seule lecture par serveur : la liste bouge peu
async function renderExchange() {
  clearTimeout(exchangeTimer);
  const kind = exchangeKind();
  if (!kind || !state) return;
  $("exchange-title").textContent = EXCHANGES[kind];
  $("exchange-enabled").checked = state.exchanges[kind].enabled;
  const usual = state.exchanges[kind].guild ?? state.guilds.find((g) => g.shameless)?.id;
  const guild = [exchangeGuild[kind], usual].map((id) => state.guilds.find((g) => g.id === id)).find(Boolean) ?? state.guilds[0];
  if (!guild) return notify("Le bot n'est sur aucun serveur.", true);
  fillSelect($("exchange-guild"), state.guilds, guild.id, "", "");
  $("exchange-guild").firstChild.remove();
  $("exchange-guild-label").hidden = state.guilds.length < 2;

  let page, people, channels;
  try {
    [page, [people, { channels }]] = await Promise.all([call("GET", `/api/exchanges/${kind}/${guild.id}`),
      guildMembers[guild.id] ?? Promise.all([call("GET", `/api/guilds/${guild.id}/members`), call("GET", `/api/guilds/${guild.id}`)])]);
  } catch (error) {
    return notify(error.message, true);
  }
  if (page.signup?.people.some((s) => !people.some((p) => p.id === s.id))) { // arrivé depuis, ou reparti
    people = await call("GET", `/api/guilds/${guild.id}/members`).catch(() => people);
  }
  guildMembers[guild.id] = [people, { channels }];
  if (exchangeKind() !== kind || $("exchange-guild").value !== guild.id) return; // page changée pendant la requête

  const current = page.draws.find((d) => d.id === page.current);
  const reachable = current ?? page.draws.find((d) => d.kind === kind && d.guild_id === guild.id && d.status === "closed" && !d.manual);
  const view = historyView[kind] ?? kind;
  const elsewhere = page.draws.some((d) => d.guild_id !== guild.id);
  const everywhere = elsewhere && $("exchange-where").value === "all";
  $("exchange-where-label").hidden = !elsewhere;
  const seen = page.draws.filter((d) => (view === "all" || d.kind === view) && (everywhere || d.guild_id === guild.id));
  const past = seen.filter((d) => d.status !== "open");
  const running = seen.filter((d) => d.status === "open").map((d) => d.name);
  const here = `${kind}/${guild.id}`;
  keep($("exchange-now"), [here, page.sending, page.report, current], () => exchangeNow(kind, page, current));
  const { signup } = page;
  const described = current ?? signup; // les infos se règlent dès les inscriptions, et suivent dans le tirage
  const infosUrl = current ? `/api/draws/${current.id}/infos` : `/api/exchanges/${kind}/${guild.id}/inscription`;
  $("exchange-infos").hidden = !described;
  if (described) keep($("exchange-infos"), [infosUrl, infoKey(described)], () => exchangeInfos(described, infosUrl), infosUrl);
  $("exchange-vote").hidden = !current;
  if (current) keep($("exchange-vote"), [current.id, page.vote, page.infos_preview], () => exchangeVote(page, current, channels), `${current.id}/${page.vote?.open}`);
  $("exchange-message").hidden = !reachable;
  if (reachable) {
    keep($("exchange-message"), [reachable.id, infoKey(reachable), page.infos_preview, reachable.people.map((p) => [p.id, p.known])],
      () => exchangeMessage(kind, page, reachable), `${reachable.id}`);
  }
  $("exchange-signup").hidden = Boolean(current);
  if (!current) keep($("exchange-signup"), [here, page.next_name, signup], () => exchangeSignup(kind, page, guild.id, channels), `${here}/${signup?.open}`);
  $("exchange-draw").hidden = Boolean(current || signup?.open);
  if (!$("exchange-draw").hidden) keep($("exchange-draw"), [here, page.next_name, page.avoidable, signup, people.length], () => exchangeDraw(kind, page, guild.id, people), here);
  const opened = [...document.querySelectorAll("#exchange-history details[open]")].map((node) => node.dataset.id);
  $("exchange-view").replaceChildren(...Object.entries({ ...EXCHANGES, all: "Les deux" }).map(([value, textContent]) => el("option", { value, textContent, selected: value === view })));
  keep($("exchange-history"), [here, view, everywhere, past, running], () => [...(running.length ? [el("p", { className: "muted", textContent:
    `En cours : ${running.join(" et ")}. Qui a offert à qui sera visible après la clôture.` })] : []), ...(past.length ? past.map((draw) => {
    const node = pastDraw(draw, guild.id);
    node.open = opened.includes(node.dataset.id);
    return node;
  }) : [el("p", { className: "empty", textContent: "Les tirages clôturés arriveront ici." })])], `${here}/${view}/${everywhere}`);
  document.querySelector("#exchange-add summary").textContent = `Ajouter un ancien ${EXCHANGES[kind]}`;
  keep(document.querySelector("#exchange-add form"), [here], () => exchangeAdd(kind, guild.id, people), here);
  keep($("exchange-tests"), [here], () => exchangeTests(kind, guild.id, people, channels));
  if (page.sending || signup?.open || page.vote?.open) exchangeTimer = setTimeout(renderExchange, page.sending ? 2000 : 15000);
}
const infoKey = (draw) => ["name", ...INFOS.map(([name]) => name)].map((name) => draw[name]);

/* Page Shameless */

// Interrupteur, titre, description, puis les salons : [réglage, libellé, type, choix vide]
const FEATURES = [
  ["links_enabled", "Liens de draft", "En MP aux Capitaines, et dans un salon pour les spectateurs.",
    [["spectator_channel_id", "Salon du lien spectateur", "text", "Le même que les annonces"]]],
  ["announces_enabled", "Annonces et récaps", "Annonce la Série, puis le récap de chaque game.",
    [["announce_channel_id", "Salon", "text"]]],
  ["votes_enabled", "Votes GROSSE MERDE", "Ouvre le vote à la fin de chaque game.",
    [["vote_channel_id", "Salon", "text"]]],
  ["pronostics_enabled", "Pronostics", "Fait pronostiquer les spectateurs avant chaque game.",
    [["pronostics_channel_id", "Salon", "text"]]],
  ["ranks_enabled", "Changements de cost", "Annonce un joueur qui change de tier après une game, de D à SS.",
    [["ranks_channel_id", "Salon", "text"]]],
  ["clips_enabled", "Clips", "Envoie sur Shameless les vidéos postées dans le salon.",
    [["clips_channel_id", "Salon", "text"]]],
  ["roles_enabled", "Rôles de cost", "Donne à chaque compte lié le rôle de son cost, de « Cost D » à « Cost SS ».", []],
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
    ...features.map((f) => (f.enabled ? row(f.label, f.ok, f.problem ?? (f.channel ? `#${f.channel.name}` : "")) : row(f.label, null, "", "Coupé"))));
}

// Nom du test, titre, description, bouton, puis les choix : [champ, libellé, liste, choix vide]
const PERSON = ["user_id", "Personne", "people", "Choisir…"];
const TEXT_CHANNEL = ["channel_id", "Salon", "text", "Choisir…"];
const TESTS = [
  ["vote", "Vote", "Un vrai bulletin avec dix faux joueurs. « Clore maintenant », dans Discord, montre le résultat.", "Poster", [TEXT_CHANNEL]],
  ["pronostics", "Pronostics", "Un bulletin. « Voir les bonnes réponses », dans Discord, montre qui a trouvé.", "Poster", [TEXT_CHANNEL]],
  ["annonce", "Annonce et récap", "L'annonce d'une Série, le récap d'une game, puis la Série gagnée.", "Poster", [TEXT_CHANNEL]],
  ["cost", "Changement de cost", "Une promotion puis une rétrogradation, avec deux faux joueurs.", "Poster", [TEXT_CHANNEL]],
  ["spectateur", "Lien spectateur", "Le message qui donne le lien de la draft.", "Poster", [TEXT_CHANNEL]],
  ["capitaine", "Lien capitaine", "Le MP reçu par un Capitaine, ou ce qui se passe quand il ne peut pas partir.", "Envoyer",
    [["mode", "Cas", "cases", null], PERSON]],
  ["vocal", "Joueurs en vocal", "Le salon que le bot choisirait et qui s'y trouve. Personne ne bouge.", "Regarder", []],
  ["clips", "Clips", "Le bot dit si la prochaine vidéo du salon serait acceptée, sans l'envoyer.", "Attendre une vidéo", [TEXT_CHANNEL]],
  ["permissions", "Permissions", "Ce qui manque au bot, salon par salon.", "Vérifier", [["channel_id", "Salon", "text", "Tous les salons"]]],
  ["connexion", "Connexion", "Uchuu appelle Shameless, et dit quand Shameless l'a appelé.", "Vérifier", []],
];
const CASES = [
  { id: "envoyer", name: "Envoyer le MP" },
  { id: "compte_non_lie", name: "Compte non lié (simulé)" },
  { id: "dm_ferme", name: "MP fermés (simulés)" },
];

function testForm([name, title, text, button, fields], url = "/api/shameless/tests", guildId = () => $("test-guild").value) {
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
    if (guildId()) body.guild_id = guildId();
    event.submitter.disabled = true;
    result.className = "result";
    result.textContent = "En cours…";
    try {
      result.textContent = (await call("POST", `${url}/${name}`, body)).text;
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
  const lists = { text: named(guild?.text, "#"), people: [] };
  if (guild) lists.people = await call("GET", `/api/guilds/${guild.id}/members`);
  if ($("test-guild").value !== (guild?.id ?? "")) return; // serveur changé pendant la requête
  fillTestSelects($("tests"), lists);
}

function fillTestSelects(root, lists) {
  root.querySelectorAll("select").forEach((select) => {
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
  if (!list.children.length) list.append(...TESTS.map((test) => testForm(test)));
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

function renderTroll() {
  $("troll-enabled").checked = state.troll.enabled;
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
  renderTroll();
  renderCommands();
  renderJournal();
  renderSettings();
  renderGuild();
  renderShameless();
  renderExchange();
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
  if (!current) return;
  $("marker").style.transform = `translateY(${current.offsetTop}px)`;
  current.parentElement.scrollLeft = current.offsetLeft - 100; // la barre défile sur mobile
}

function route() {
  const view = VIEWS.find((name) => name === location.hash.slice(1).split("/")[0]) ?? "accueil";
  document.body.dataset.view = view;
  markCurrent();
  scrollTo(0, 0);
  renderGuild();
  renderShameless();
  renderExchange();
  playEntrance();
}

const toggle = (input, name, path) => act(input, `${name} ${input.checked ? "activé" : "coupé"}.`, "PUT", path, { enabled: input.checked });
$("troll-enabled").addEventListener("change", ({ target }) => toggle(target, "Mode troll", "/api/troll"));
$("exchange-enabled").addEventListener("change", ({ target }) => toggle(target, EXCHANGES[exchangeKind()], `/api/exchanges/${exchangeKind()}`));
$("exchange-where").addEventListener("change", renderExchange);
$("exchange-view").addEventListener("change", ({ target }) => {
  historyView[exchangeKind()] = target.value;
  renderExchange();
});
$("exchange-guild").addEventListener("change", ({ target }) => {
  exchangeGuild[exchangeKind()] = target.value;
  renderExchange();
});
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
  const content = $("message-content");
  const input = $("message-files");
  const files = [...input.files];
  if (!content.value.trim() && !files.length) return notify("Écris un message ou choisis un fichier.", true);
  if (files.length > MAX_FILES) return notify(`${MAX_FILES} fichiers au plus par message.`, true);
  const heavy = files.find((file) => file.size > Number(input.dataset.limit));
  if (heavy) return notify(`${heavy.name} est trop lourd : ${Number(input.dataset.limit) / MB} Mo maximum.`, true);

  const body = new FormData();
  body.append("channel_id", $("message-channel").value);
  body.append("content", content.value);
  for (const file of files) body.append("files", file);
  const button = event.submitter;
  button.textContent = files.length ? "Envoi…" : "Envoyer";
  if (await act(button, "Message envoyé.", "POST", `/api/guilds/${event.target.dataset.guild}/messages`, body)) content.value = input.value = "";
  button.textContent = "Envoyer";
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
for (const node of [...["exchange-infos", "exchange-message", "exchange-signup", "exchange-vote", "exchange-draw", "exchange-history"].map($), document.querySelector("#exchange-add form")]) {
  node.addEventListener("input", () => { node.dataset.dirty = "1"; });
}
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
