const $ = (id) => document.getElementById(id);
const REFRESH_MS = 15000;
const VIEWS = ["accueil", "modules", "commandes", "journal", "reglages", "serveur"];
const DAYS = 14;
const LEVELS = { INFO: "Info", WARNING: "Alerte", ERROR: "Erreur", CRITICAL: "Erreur" };
const GROUPS = { santa: "Secret Santa", troll: "Troll" };
let state = null;
let noticeTimer;

// Toujours du texte, jamais du HTML : noms, pseudos et logs viennent de l'extérieur
function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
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
    state = await call("GET", "/api/state");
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

function fact(name, value) {
  return el("div", {}, el("dt", { textContent: name }), el("dd", { textContent: value }));
}

function guildFacts(guild) {
  const facts = el("dl", { className: "facts" }, fact("Membres", guild.members.toLocaleString("fr-FR")));
  if (guild.joined_at) facts.append(fact("Présent depuis", new Date(guild.joined_at * 1000).toLocaleDateString("fr-FR", { dateStyle: "medium" })));
  if (guild.shameless) {
    const active = state.shameless.filter((m) => m.active).map((m) => m.name);
    facts.append(fact("Shameless", active.join(", ") || "Aucun module configuré"));
  }
  return facts;
}

function santaMeter({ year, sent, total }, label = `Secret Santa ${year}`) {
  return el("div", { className: "meter" },
    el("div", {}, label, el("span", { textContent: `${sent} MP envoyés sur ${total}` })),
    el("progress", { value: sent, max: total, ariaLabel: `MP du Secret Santa ${year}` }));
}

const guildIcon = (guild) => el("span", { className: "icon", ariaHidden: "true" }, picture(guild.icon, guild.name));

function guildCard(guild) {
  const card = el("li", { className: "card guild" },
    el("div", { className: "card-head" }, guildIcon(guild), el("h3", {}, el("a", { href: `#serveur/${guild.id}`, textContent: guild.name }))),
    guildFacts(guild));
  if (guild.santa) card.append(santaMeter(guild.santa));
  return card;
}

function askToLeave(guild, button) {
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
  $("status").className = state.bot.online ? "online" : "offline";
  $("status").textContent = state.bot.online ? "En ligne" : "Hors ligne";
  const errors = state.journal.filter((e) => e.level === "ERROR" || e.level === "CRITICAL").length;
  $("stat-guilds").textContent = state.guilds.length;
  $("stat-members").textContent = state.guilds.reduce((sum, g) => sum + g.members, 0).toLocaleString("fr-FR");
  $("stat-errors").textContent = errors;
  $("stat-errors").classList.toggle("bad", errors > 0);
  state.guilds.sort((a, b) => b.members - a.members);
  $("guilds").replaceChildren(...state.guilds.map(guildCard));
  if (!state.guilds.length) $("guilds").append(el("li", { className: "empty", textContent: "Uchuu n'est sur aucun serveur. Invite-le depuis le portail développeur Discord." }));
  renderUsage();
  $("recent").replaceChildren(...state.journal.slice(0, 5).map((e) => logLine(e)));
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
  $("stat-uses").textContent = total.toLocaleString("fr-FR");
  const short = (date) => date.toLocaleDateString("fr-FR", { day: "numeric", month: "short" });

  $("chart").replaceChildren(total ? el("div", { className: "bars" }, ...days.map((day, i) => {
    const bar = el("span", { className: "bar" });
    bar.style.height = `${(day.count / most) * 100}%`;
    const label = `${day.date.toLocaleDateString("fr-FR", { weekday: "long", day: "numeric", month: "long" })} : ${day.count}`;
    const column = el("div", { className: "column", tabIndex: 0, role: "img", ariaLabel: label },
      el("div", { className: "plot" }, bar), el("span", { className: "tip", textContent: label }));
    if (day.count === most && days.findIndex((d) => d.count === most) === i) bar.append(el("b", { textContent: day.count }));
    if (i % 3 === 1) column.append(el("span", { className: "tick", textContent: short(day.date) }));
    return column;
  })) : el("p", { className: "empty", textContent: "Aucune commande utilisée depuis l'installation du suivi." }));
  $("chart-table").replaceChildren(
    el("tr", {}, el("th", { textContent: "Jour", scope: "col" }), el("th", { textContent: "Commandes", scope: "col" })),
    ...days.map((day) => el("tr", {}, el("td", { textContent: short(day.date) }), el("td", { textContent: day.count }))));

  const top = [...byCommand].sort((a, b) => b[1] - a[1]).slice(0, 5);
  $("top").replaceChildren(...top.map(([command, count]) => el("li", {},
    el("div", {}, el("code", { textContent: state.prefix + command })), el("b", { textContent: count.toLocaleString("fr-FR") }))));
  if (!top.length) $("top").append(el("li", { className: "empty", textContent: "Rien pour l'instant." }));
}

function logLine(entry) {
  return el("li", {},
    el("time", { textContent: new Date(entry.at * 1000).toLocaleTimeString("fr-FR") }),
    el("span", { className: `level ${entry.level}`, textContent: LEVELS[entry.level] ?? entry.level }),
    el("span", { textContent: entry.text }));
}

/* Page d'un serveur */

const openGuild = () => state?.guilds.find((g) => location.hash === `#serveur/${g.id}`);

async function renderGuild() {
  if (document.body.dataset.view !== "serveur" || !state) return;
  const guild = openGuild();
  if (!guild) { location.hash = "accueil"; return; }
  $("guild-head").replaceChildren(guildIcon(guild), el("h1", { textContent: guild.name }));
  const leave = el("button", { type: "button", className: "btn danger", textContent: "Quitter ce serveur" });
  leave.addEventListener("click", () => askToLeave(guild, leave));
  $("guild-facts").replaceChildren(el("h2", { textContent: "Le serveur" }), guildFacts(guild), el("div", { className: "card-foot" }, leave));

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
  const nodes = [el("h2", { textContent: `Secret Santa ${guild.santa.year}` }), santaMeter(guild.santa, "Tirages")];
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

/* Autres pages */

function renderModules() {
  document.querySelectorAll("[data-toggle]").forEach((input) => { input.checked = state[input.dataset.toggle].enabled; });
  $("shameless").replaceChildren(...state.shameless.map((module) => el("li", {},
    el("div", {}, module.name, module.active ? "" : el("small", {}, "Renseigne ", el("code", { textContent: module.setting }), " pour l'activer")),
    el("span", { className: module.active ? "badge on" : "badge", textContent: module.active ? "Actif" : "Éteint" }))));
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
    fact("Discord", state.bot.online ? "Connecté" : "Déconnecté"),
    fact("Latence", latency_ms === null ? "Inconnue" : `${latency_ms} ms`),
    fact("Démarré le", new Date(started_at * 1000).toLocaleString("fr-FR", { dateStyle: "long", timeStyle: "short" })));
}

function renderCommands() {
  const { prefix } = state;
  // Le texte d'aide met les commandes entre `accents graves`
  const help = (text) => text.split("`").map((part, i) => (i % 2 ? el("code", { textContent: part }) : part));
  const groups = Map.groupBy(state.commands, (c) => GROUPS[c.name.split(" ")[0]] ?? "Général");
  $("commands").replaceChildren(...[...groups].map(([title, commands]) => el("section", { className: "card" },
    el("h2", { textContent: title }),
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
}

function route() {
  const view = VIEWS.find((name) => name === location.hash.slice(1).split("/")[0]) ?? "accueil";
  document.body.dataset.view = view;
  document.querySelectorAll("nav a").forEach((link) => {
    if (link.hash === `#${view === "serveur" ? "accueil" : view}`) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  scrollTo(0, 0);
  renderGuild();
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
