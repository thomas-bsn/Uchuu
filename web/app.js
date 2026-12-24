const $ = (id) => document.getElementById(id);
const REFRESH_MS = 15000;
let state = null;

// Toujours textContent : noms de serveurs, pseudos et logs viennent de l'extérieur
function el(tag, className, ...children) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.append(...children);
  return node;
}

function showError(message) {
  $("error").textContent = message;
  $("error").hidden = !message;
}

async function call(method, path, body) {
  const response = await fetch(`/admin/api${path}`, {
    method,
    headers: { "X-Uchuu": "1", ...(body && { "Content-Type": "application/json" }) },
    body: body && JSON.stringify(body),
  }).catch(() => { throw new Error("Bot injoignable."); });
  if (response.ok) return response.status === 204 ? null : response.json();
  const { detail } = await response.json().catch(() => ({}));
  if (response.status === 503) throw new Error("Le bot démarre, réessaie dans un instant.");
  throw new Error(typeof detail === "string" ? detail : `Demande refusée (${response.status}).`);
}

async function refresh() {
  try {
    state = await call("GET", "/state");
    showError("");
    render();
  } catch (error) {
    $("status").textContent = "État inconnu";
    showError(error.message);
  }
}

// Recharge toujours l'état ensuite : un interrupteur refusé reprend sa vraie position
async function act(control, method, path, body) {
  control.disabled = true;
  let failure = "";
  try {
    await call(method, path, body);
  } catch (error) {
    failure = error.message;
  }
  await refresh();
  control.disabled = false;
  if (failure) showError(failure);
  return !failure;
}

function dangerButton(label, name, onClick) {
  const button = el("button", "danger", label);
  button.type = "button";
  button.setAttribute("aria-label", `${label} ${name}`);
  button.addEventListener("click", () => onClick(button));
  return button;
}

function guildRow(guild) {
  const icon = el(guild.icon ? "img" : "span", "icon");
  if (guild.icon) { icon.src = guild.icon; icon.alt = ""; } else { icon.textContent = guild.name[0]; }
  const facts = [`${guild.members} membres`];
  if (guild.joined_at) facts.push(`depuis le ${new Date(guild.joined_at * 1000).toLocaleDateString("fr-FR")}`);
  if (guild.shameless) facts.push("serveur Shameless");
  if (guild.santa) facts.push(`Secret Santa ${guild.santa.year} : ${guild.santa.sent}/${guild.santa.total} MP`);
  const warning = guild.shameless ? "\n\nC'est le serveur Shameless : annonces, votes et clips s'arrêteront." : "";
  return el("li", "", icon,
    el("div", "grow", el("div", "", guild.name), el("div", "muted", facts.join(" · "))),
    dangerButton("Quitter", guild.name, (button) => {
      if (confirm(`Faire quitter « ${guild.name} » au bot ? Il faudra le réinviter pour revenir.${warning}`))
        act(button, "DELETE", `/guilds/${guild.id}`);
    }));
}

function renderJournal() {
  const entries = state.journal.filter((e) => !$("problems").checked || e.level !== "INFO");
  $("journal").replaceChildren(...entries.map((entry) => el("li", "",
    el("time", "", new Date(entry.at * 1000).toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "medium" })),
    el("span", `grow ${entry.level}`, entry.text))));
  if (!entries.length) $("journal").append(el("li", "muted", "Rien depuis le dernier démarrage."));
}

function render() {
  $("status").textContent = state.bot.online ? `${state.bot.name} est en ligne` : "Déconnecté de Discord";
  $("guilds").replaceChildren(...state.guilds.map(guildRow));
  if (!state.guilds.length) $("guilds").append(el("li", "muted", "Le bot n'est sur aucun serveur."));
  $("troll").checked = state.troll.enabled;
  $("santa").checked = state.santa.enabled;
  $("shameless").replaceChildren(...state.shameless.map((module) => el("li", "",
    el("span", "grow", module.name), el("span", "muted", module.active ? "Actif" : "Non configuré"))));
  if (document.activeElement !== $("prefix")) $("prefix").value = state.prefix;
  $("targets").replaceChildren(...state.troll.targets.map((target) => el("li", "",
    el("div", "grow", el("div", "", target.name), el("div", "muted", target.id)),
    dangerButton("Retirer", target.name, (button) => act(button, "DELETE", `/targets/${target.id}`)))));
  if (!state.troll.targets.length) $("targets").append(el("li", "muted", "Aucune target."));
  renderJournal();
}

$("troll").addEventListener("change", (e) => act(e.target, "PUT", "/troll", { enabled: e.target.checked }));
$("santa").addEventListener("change", (e) => act(e.target, "PUT", "/santa", { enabled: e.target.checked }));
$("problems").addEventListener("change", () => state && renderJournal());
$("prefix-form").addEventListener("submit", (e) => {
  e.preventDefault();
  act(e.submitter, "PUT", "/prefix", { prefix: $("prefix").value });
});
$("target-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  // ID envoyé en texte : un nombre JavaScript perdrait les derniers chiffres
  if (await act(e.submitter, "POST", "/targets", { user_id: $("target-id").value, name: $("target-name").value }))
    e.target.reset();
});

refresh();
setInterval(() => document.hidden || refresh(), REFRESH_MS);
