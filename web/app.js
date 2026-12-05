// Page unique : le menu (index.html) reste, le corps change selon l'adresse.
// Chaque page : son conteneur <div data-page> dans index.html (contenu), web/pages/<page>.css
// (règles sous .page-<page>) et .js (module dont mount(conteneur) fait vivre la page, et
// show(), s'il existe, appelé à chaque affichage). Une page est construite à sa première
// visite, Graphiques dès le chargement (elle ajoute au menu un onglet par fichier de
// dashboard/charts/), puis seulement masquée ou affichée : elle garde ses réglages et continue
// de recevoir. Le serveur renvoie index.html pour l'adresse de chaque onglet : rechargement et
// favoris marchent.

import { markCurrent } from "/common.js";
import * as admin from "/pages/admin.js";
import * as charts from "/pages/charts.js";
import * as dashboard from "/pages/dashboard.js";

const modules = { admin, charts, dashboard };
const PAGES = { "": "dashboard", graphiques: "charts", administration: "admin" };  // 1er niveau
const pages = [...document.querySelectorAll("main > [data-page]")];
const mounted = new Set();

function mount(name) {
  if (mounted.has(name)) return;
  mounted.add(name);
  modules[name].mount(pages.find(page => page.dataset.page === name));
}

// Page de l'adresse, d'après son premier niveau (/graphiques/climat : charts) ; adresse
// inconnue : Commandes.
function open() {
  const name = PAGES[location.pathname.split("/")[1]] ?? "dashboard";
  pages.forEach(page => { page.hidden = page.dataset.page !== name; });
  mount(name);
  modules[name].show?.();
  markCurrent();
}

document.querySelector("nav").addEventListener("click", e => {
  const a = e.target.closest("a");
  if (!a || e.button || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;  // nouvel onglet…
  e.preventDefault();
  if (a.pathname !== location.pathname) history.pushState(null, "", a.href);
  open();
});
window.addEventListener("popstate", open);

mount("charts");
open();
