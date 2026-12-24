const $ = (id) => document.getElementById(id);
const REFRESH_MS = 15000;
const VIEWS = ["univers", "modules", "commandes", "journal"];
const PLANETS = ["#ff8f6b", "#7fe0c3", "#ff9ec4", "#c9b6ff", "#ffc145"];
const LEVELS = { INFO: "", WARNING: "Alerte", ERROR: "Erreur", CRITICAL: "Erreur" };
let state = null;
let selected = null;
let drawn = "";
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
    if (!state) $("headline").textContent = "Uchuu ne répond pas";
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

const plural = (n, word) => `${n} ${word}${n > 1 ? "s" : ""}`;
const picture = (url, name) => (url ? el("img", { src: url, alt: "" }) : name[0].toUpperCase());

/* Univers : les plus anciens serveurs près du soleil, taille selon les membres */

function drawPlanets() {
  const key = JSON.stringify(state.guilds.map((g) => [g.id, g.name, g.icon, g.members]));
  if (key === drawn) return; // sinon les orbites repartiraient de zéro à chaque rafraîchissement
  drawn = key;
  const rings = Math.min(state.guilds.length, 4);
  const most = Math.max(...state.guilds.map((g) => g.members), 1);
  const perRing = Math.ceil(state.guilds.length / rings);
  const nodes = [];
  state.guilds.forEach((guild, i) => {
    const ring = Math.floor(i / perRing);
    const radius = rings === 1 ? 33 : 23 + (ring * 17) / (rings - 1);
    if (i % perRing === 0) {
      const orbit = el("li", { className: "orbit", ariaHidden: "true" });
      orbit.style.setProperty("--radius", radius);
      nodes.push(orbit);
    }
    const button = el("button", { type: "button" }, picture(guild.icon, guild.name));
    button.setAttribute("aria-label", `${guild.name}, ${plural(guild.members, "membre")}`);
    button.dataset.guild = guild.id;
    button.addEventListener("click", () => { selected = guild.id; renderGuild(); });
    const planet = el("li", { className: "planet" }, button, el("span", { textContent: guild.name, ariaHidden: "true" }));
    const start = ring * 137 + ((i % perRing) * 360) / perRing - 60;
    planet.style.setProperty("--radius", radius);
    planet.style.setProperty("--start", `${start}deg`);
    planet.style.setProperty("--year", `${160 + ring * 80}s`);
    planet.style.setProperty("--size", `${Math.round(44 + 36 * Math.sqrt(guild.members / most))}px`);
    planet.style.setProperty("--planet", PLANETS[i % PLANETS.length]);
    nodes.push(planet);
  });
  $("planets").replaceChildren(...nodes);
}

function renderGuild() {
  const index = Math.max(state.guilds.findIndex((g) => g.id === selected), 0);
  const guild = state.guilds[index];
  document.querySelectorAll("[data-guild]").forEach((b) => b.setAttribute("aria-pressed", b.dataset.guild === guild?.id));
  if (!guild) return $("guild").replaceChildren();
  selected = guild.id;
  $("guild").style.setProperty("--planet", PLANETS[index % PLANETS.length]);
  const since = guild.joined_at && new Date(guild.joined_at * 1000).toLocaleDateString("fr-FR", { dateStyle: "long" });
  const nodes = [el("h2", { textContent: guild.name }),
    el("p", { textContent: plural(guild.members, "membre") + (since ? `, Uchuu y est depuis le ${since}.` : ".") })];
  if (guild.shameless) {
    const active = state.shameless.filter((m) => m.active).map((m) => m.name);
    nodes.push(el("p", { textContent: active.length ? `Shameless y gère : ${active.join(", ")}.` : "Serveur Shameless, aucun module configuré." }));
  }
  if (guild.santa) {
    const { year, sent, total } = guild.santa;
    nodes.push(el("p", { textContent: `Secret Santa ${year} : ${sent} MP envoyés sur ${total}.` }),
      el("progress", { value: sent, max: total, ariaLabel: `MP du Secret Santa ${year}` }));
  }
  const leave = el("button", { type: "button", className: "quiet", textContent: "Quitter ce serveur" });
  leave.addEventListener("click", () => askToLeave(guild, leave));
  $("guild").replaceChildren(...nodes, leave);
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

function renderUniverse() {
  state.guilds.sort((a, b) => (a.joined_at ?? 0) - (b.joined_at ?? 0));
  const count = state.guilds.length;
  $("sun").classList.toggle("off", !state.bot.online);
  $("headline").textContent = !state.bot.online ? "Uchuu est hors ligne"
    : count ? `Uchuu veille sur ${plural(count, "serveur")}` : "Uchuu n'est encore sur aucun serveur";
  const errors = state.journal.filter((e) => e.level === "ERROR" || e.level === "CRITICAL").length;
  $("health").replaceChildren(errors
    ? el("a", { href: "#journal", textContent: `Voir ${errors > 1 ? `les ${errors} erreurs récentes` : "l'erreur récente"}` })
    : "Aucune erreur récente.");
  drawPlanets();
  renderGuild();
}

/* Autres pages */

function renderModules() {
  document.querySelectorAll("[data-toggle]").forEach((input) => { input.checked = state[input.dataset.toggle].enabled; });
  $("shameless").replaceChildren(...state.shameless.map((module) => el("li", {},
    el("div", {}, module.name, module.active ? "" : el("small", { textContent: `Pour l'activer : ${module.setting}` })),
    module.active ? el("b", { textContent: "Actif" }) : "Éteint")));
  $("targets").replaceChildren(...state.troll.targets.map((target) => {
    const remove = el("button", { type: "button", className: "quiet", textContent: "Retirer", ariaLabel: `Retirer ${target.name}` });
    remove.addEventListener("click", () => act(remove, `${target.name} n'est plus une target.`, "DELETE", `/api/targets/${target.id}`));
    const avatar = target.avatar ? el("img", { src: target.avatar, alt: "", className: "avatar" })
      : el("span", { className: "avatar", ariaHidden: "true", textContent: target.name[0].toUpperCase() });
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
  $("commands").replaceChildren(...state.commands.map((command) => el("div", {},
    el("dt", {}, prefix + command.name, el("span", { textContent: command.usage ? ` ${command.usage}` : "" })),
    el("dd", {}, ...help(command.help)))));
}

function renderJournal() {
  const entries = state.journal.filter((e) => !$("problems").checked || e.level !== "INFO");
  const days = Map.groupBy(entries, (e) => new Date(e.at * 1000).toLocaleDateString("fr-FR", { weekday: "long", day: "numeric", month: "long" }));
  $("entries").replaceChildren(...[...days].flatMap(([day, lines]) => [
    el("h2", { textContent: day[0].toUpperCase() + day.slice(1) }),
    el("ul", {}, ...lines.map((e) => el("li", {},
      el("time", { textContent: new Date(e.at * 1000).toLocaleTimeString("fr-FR") }),
      el("span", { className: e.level, textContent: LEVELS[e.level] ?? e.level }),
      el("span", { textContent: e.text })))),
  ]));
  if (!entries.length) $("entries").append(el("p", { className: "empty", textContent: "Rien à signaler depuis le dernier démarrage du bot." }));
}

function render() {
  renderUniverse();
  renderModules();
  renderCommands();
  renderJournal();
}

function route() {
  const view = VIEWS.includes(location.hash.slice(1)) ? location.hash.slice(1) : "univers";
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
