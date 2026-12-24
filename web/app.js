const $ = (id) => document.getElementById(id);
const REFRESH_MS = 15000;
const VIEWS = ["accueil", "modules", "commandes", "journal"];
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

function guildCard(guild) {
  const leave = el("button", { type: "button", className: "btn danger", textContent: "Quitter", ariaLabel: `Quitter ${guild.name}` });
  leave.addEventListener("click", () => askToLeave(guild, leave));
  const facts = el("dl", { className: "facts" }, fact("Membres", guild.members.toLocaleString("fr-FR")));
  if (guild.joined_at) facts.append(fact("Présent depuis", new Date(guild.joined_at * 1000).toLocaleDateString("fr-FR", { dateStyle: "medium" })));
  const card = el("li", { className: "card guild" },
    el("div", { className: "card-head" }, el("span", { className: "icon", ariaHidden: "true" }, picture(guild.icon, guild.name)),
      el("h3", { textContent: guild.name })), facts);
  if (guild.shameless) {
    const active = state.shameless.filter((m) => m.active).map((m) => m.name);
    facts.append(fact("Shameless", active.join(", ") || "Aucun module configuré"));
  }
  if (guild.santa) {
    const { year, sent, total } = guild.santa;
    card.append(el("div", { className: "meter" },
      el("div", {}, `Secret Santa ${year}`, el("span", { textContent: `${sent} MP envoyés sur ${total}` })),
      el("progress", { value: sent, max: total, ariaLabel: `MP du Secret Santa ${year}` })));
  }
  card.append(el("div", { className: "card-foot" }, leave));
  return card;
}

function askToLeave(guild, button) {
  $("leave-title").textContent = `Quitter ${guild.name} ?`;
  $("leave-text").textContent = "Uchuu ne pourra revenir que si quelqu'un le réinvite."
    + (guild.shameless ? " C'est le serveur Shameless : annonces, votes et clips s'arrêteront." : "");
  $("leave").returnValue = "";
  $("leave").onclose = () => {
    if ($("leave").returnValue === "leave") act(button, `Uchuu a quitté ${guild.name}.`, "DELETE", `/api/guilds/${guild.id}`);
  };
  $("leave").showModal();
}

function renderHome() {
  $("status").className = state.bot.online ? "online" : "offline";
  $("status").textContent = state.bot.online ? "En ligne" : "Hors ligne";
  const errors = state.journal.filter((e) => e.level === "ERROR" || e.level === "CRITICAL").length;
  $("stat-guilds").textContent = state.guilds.length;
  $("stat-members").textContent = state.guilds.reduce((sum, g) => sum + g.members, 0).toLocaleString("fr-FR");
  $("stat-targets").textContent = state.troll.targets.length;
  $("stat-errors").textContent = errors;
  $("stat-errors").classList.toggle("bad", errors > 0);
  state.guilds.sort((a, b) => b.members - a.members);
  $("guilds").replaceChildren(...state.guilds.map(guildCard));
  if (!state.guilds.length) $("guilds").append(el("li", { className: "empty", textContent: "Uchuu n'est sur aucun serveur. Invite-le depuis le portail développeur Discord." }));
  $("recent").replaceChildren(...state.journal.slice(0, 5).map((e) => logLine(e)));
}

function logLine(entry) {
  return el("li", {},
    el("time", { textContent: new Date(entry.at * 1000).toLocaleTimeString("fr-FR") }),
    el("span", { className: `level ${entry.level}`, textContent: LEVELS[entry.level] ?? entry.level }),
    el("span", { textContent: entry.text }));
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

function renderCommands() {
  if (document.activeElement !== $("prefix")) $("prefix").value = state.prefix;
  renderCommandList(state.prefix);
}

function renderCommandList(prefix) {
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
  const entries = state.journal.filter((e) => !$("problems").checked || e.level !== "INFO");
  const days = Map.groupBy(entries, (e) => new Date(e.at * 1000).toLocaleDateString("fr-FR", { weekday: "long", day: "numeric", month: "long" }));
  $("entries").replaceChildren(...[...days].map(([day, lines]) => el("section", { className: "card" },
    el("h2", { textContent: day[0].toUpperCase() + day.slice(1) }),
    el("ul", { className: "log" }, ...lines.map(logLine)))));
  if (!entries.length) $("entries").append(el("p", { className: "empty", textContent: "Rien à signaler depuis le dernier démarrage du bot." }));
}

function render() {
  renderHome();
  renderModules();
  renderCommands();
  renderJournal();
}

function route() {
  const view = VIEWS.includes(location.hash.slice(1)) ? location.hash.slice(1) : "accueil";
  document.body.dataset.view = view;
  document.querySelectorAll("nav a").forEach((link) => {
    if (link.hash === `#${view}`) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  scrollTo(0, 0);
}

document.querySelectorAll("[data-toggle]").forEach((input) => input.addEventListener("change", () => {
  const name = input.dataset.toggle === "troll" ? "Mode troll" : "Secret Santa";
  act(input, `${name} ${input.checked ? "activé" : "coupé"}.`, "PUT", `/api/${input.dataset.toggle}`, { enabled: input.checked });
}));
$("prefix").addEventListener("input", () => state && renderCommandList($("prefix").value));
$("prefix-form").addEventListener("submit", (event) => {
  event.preventDefault();
  act(event.submitter, "Préfixe enregistré.", "PUT", "/api/prefix", { prefix: $("prefix").value });
});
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
