// Onglet Graphiques : un sous-onglet par fichier de dashboard/charts/ (adresse
// /graphiques/<nom>), avec ses graphiques et ses propres réglages (durée, début, Direct) ; au
// départ ceux du fichier (duration, direct), ensuite gardés quand on change de sous-onglet.
// Revenir à l'onglet Graphiques ramène au dernier sous-onglet affiché.
// Glisser sur un graphique zoome (tous ceux du sous-onglet suivent) ; pendant le zoom, les
// réglages laissent la place à « Annuler zoom » (ou double-clic), et le Direct continue de
// recevoir sans redessiner.
// Hors direct, la période part de la date de début choisie (mise à l'heure du début affiché
// quand on quitte le direct) ; en direct, elle finit maintenant.
// « Direct » : les valeurs enregistrées par le datalog arrivent par le WebSocket et s'ajoutent
// aux courbes ; la période glisse pour finir à la dernière valeur reçue. Désactivé quand la
// connexion est fermée faute de page visible.
// La liste des sous-onglets arrive aussi par le WebSocket (message init, renvoyé après chaque
// rechargement de la configuration) : un fichier modifié s'affiche sans recharger la page.

import { banner, el, request, send, subscribe } from "/common.js";
import { createPlot } from "/plot.js";

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;
const PERIODS = [["5 min", 5 * MINUTE], ["20 min", 20 * MINUTE], ["1 h", HOUR], ["4 h", 4 * HOUR],
  ["12 h", 12 * HOUR], ["1 jour", DAY], ["4 jours", 4 * DAY], ["1 semaine", 7 * DAY],
  ["1 mois", 30 * DAY]];

export function mount(page) {
  const bar = page.querySelector("#tabs");
  const template = page.querySelector("#tab");
  const nav = document.querySelector('nav a[data-page="charts"]');
  const show = banner(page);
  let tabs = [];  // sous-onglets, dans l'ordre des fichiers
  let shown = nameOf(location.pathname);  // sous-onglet affiché

  // Sous-onglet affiché ; nom inconnu : le premier. L'onglet Graphiques du menu y ramène.
  function select(name) {
    const tab = tabs.find(t => t.name === name) || tabs[0];
    if (!tab) return;
    shown = tab.name;
    tabs.forEach(t => {
      t.panel.hidden = t !== tab;
      t.link.toggleAttribute("aria-current", t === tab);
    });
    nav.href = tab.link.href;
  }

  const sendLive = () => send({ type: "live", on: tabs.some(t => t.live()) });

  function receive(m) {
    if (m.type === "init") {
      build(m.tabs);
      sendLive();  // nouvelle connexion : le serveur l'ignore
    }
    tabs.forEach(t => t.receive(m));
  }

  // Garde les sous-onglets déjà là (et leurs réglages), crée les nouveaux, retire les disparus.
  function build(list) {
    const old = tabs;
    tabs = list.map(def => {
      const tab = old.find(t => t.name === def.name) || createTab(def);
      tab.link.textContent = def.title;
      tab.build(def.charts);
      return tab;
    });
    old.filter(t => !tabs.includes(t)).forEach(t => t.remove());
    bar.replaceChildren(...tabs.map(t => t.link));
    page.append(...tabs.map(t => t.panel));
    show(tabs.length ? "" : "Aucun graphique : un fichier par sous-onglet dans dashboard/charts/.");
    select(shown);
  }

  function createTab(def) {
    const panel = template.content.firstElementChild.cloneNode(true);
    const box = panel.querySelector(".charts");
    const liveBox = panel.querySelector(".live input");
    const fromInput = panel.querySelector(".from");
    const controls = panel.querySelector(".controls");
    const unzoom = panel.querySelector(".unzoom");
    const nowButton = panel.querySelector(".now");
    const show = banner(panel);
    const link = el("a", { href: `/graphiques/${encodeURIComponent(def.name)}` });
    let period = PERIODS.find(([label]) => label === def.duration)?.[1] ?? DAY;
    let zoomed = false;
    let pending = false;  // valeurs reçues en Direct pendant le zoom, pas encore dessinées
    let start = 0;
    let end = 0;
    let views = [];  // { chart, plot, points: [[ms, valeur], ...] par série }
    let charts = null;  // liste affichée, telle que reçue
    let redraw = null;  // tracé en attente (au plus un par image)

    function toolbar() {
      const periodBox = panel.querySelector(".period");
      periodBox.append(...PERIODS.map(([label, ms]) => new Option(label, ms, false, ms === period)));
      periodBox.onchange = () => { period = +periodBox.value; refresh(); };
      panel.querySelector(".reload").onclick = refresh;
      unzoom.onclick = draw;  // redessine sur la période (à jour si Direct), ce qui sort du zoom
      fromInput.onchange = refresh;
      nowButton.onclick = () => {  // fin dans 5 s (début arrondi à la minute supérieure)
        fromInput.value = localInput(Math.ceil((Date.now() + 5000 - period) / MINUTE) * MINUTE);
        refresh();
      };
      liveBox.checked = fromInput.hidden = nowButton.hidden = def.live;
      liveBox.onchange = () => {
        sendLive();
        fromInput.hidden = nowButton.hidden = liveBox.checked;
        if (liveBox.checked) {
          refresh();  // repart d'un historique à jour
        } else {
          fromInput.value = localInput(start);  // la vue reste celle du direct, déjà chargée
        }
      };
      link.onclick = e => {
        if (e.button || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;  // nouvel onglet…
        e.preventDefault();
        if (link.pathname !== location.pathname) history.pushState(null, "", link.href);
        select(def.name);
      };
    }

    function setZoomed(value) {
      zoomed = value;
      if (!value && pending) redraw = redraw || requestAnimationFrame(draw);
      controls.hidden = value;
      unzoom.hidden = !value;
    }

    function draw() {
      redraw = null;
      pending = false;
      views.forEach(v => v.plot.setData(v.points, start, end));
    }

    async function refresh() {
      const from = fromInput.value ? new Date(fromInput.value).getTime() : NaN;
      if (liveBox.checked || Number.isNaN(from)) {
        end = Date.now();
        start = end - period;
        if (!liveBox.checked) fromInput.value = localInput(start);
      } else {
        start = from;
        end = start + period;
      }
      fromInput.max = localInput(Date.now());
      try {
        const results = await Promise.all(views.map(({ chart }) => Promise.all(chart.series.map(s =>
          request(`/api/history?path=${encodeURIComponent(s.path)}&start=${start}&end=${end}`)))));
        results.forEach((answers, i) => { views[i].points = answers.map(a => a.points); });
        draw();
        show("");
      } catch (err) {
        show(`Lecture de l'historique impossible (${err.message})`);
      }
    }

    // --- Direct ----------------------------------------------------------------

    // Oublie les points sortis de la période, sauf le dernier, ramené à start (état au début).
    function trim(points) {
      let first = 0;
      while (first + 1 < points.length && points[first + 1][0] <= start) first++;
      const kept = points.slice(first);
      if (kept.length && kept[0][0] < start) kept[0] = [start, kept[0][1]];
      return kept;
    }

    // Les points arrivent tels que le datalog les enregistre (hystérésis comprise) : le direct
    // montre la même chose que l'historique relu.
    function receive(m) {
      if (m.type === "idle" && liveBox.checked) {
        liveBox.checked = false;
        liveBox.onchange();
      }
      if (m.type !== "datalog" || !liveBox.checked) return;
      let changed = false;
      let at = 0;
      m.points.forEach(([path, t, value]) => views.forEach(v => v.chart.series.forEach((s, i) => {
        if (s.path !== path) return;
        if (typeof value !== ({ bool: "boolean", state: "string" }[s.type] ?? "number")) return;
        const points = v.points[i];
        const last = points[points.length - 1];
        if (last && last[0] >= t) return;  // déjà connu
        points.push([t, value]);
        changed = true;
        at = Math.max(at, t);
      })));
      if (!changed) return;
      if (at > end) {  // la période glisse jusqu'à la nouvelle valeur, même durée
        end = at;
        start = end - period;
        views.forEach(v => { v.points = v.points.map(trim); });
      }
      if (zoomed) pending = true;
      else redraw = redraw || requestAnimationFrame(draw);
    }

    // Construit les graphiques, si la liste a changé, puis relit l'historique (aussi à la
    // reconnexion : rien de manqué entre-temps).
    function build(list) {
      if (JSON.stringify(list) !== JSON.stringify(charts)) {
        charts = list;
        views.forEach(v => v.plot.destroy());
        box.replaceChildren();
        views = charts.map(view);
      }
      if (!charts.length) {
        show("Aucun graphique dans ce fichier.");
        return;
      }
      refresh();
    }

    function view(chart) {
      const area = el("div");
      box.append(el("section", { className: "chart card" }, el("h2", { textContent: chart.title }), area));
      return { chart, plot: createPlot(area, chart.series, `graphiques/${def.name}`, setZoomed),
        points: chart.series.map(() => []) };
    }

    function remove() {
      views.forEach(v => v.plot.destroy());
      panel.remove();
    }

    toolbar();
    return { name: def.name, link, panel, build, receive, remove, live: () => liveBox.checked };
  }

  window.addEventListener("popstate", () => {
    if (nameOf(location.pathname)) select(nameOf(location.pathname));
  });
  subscribe(receive);
}

// Nom du sous-onglet dans l'adresse (/graphiques/<nom>), "" sans.
function nameOf(path) {
  return decodeURIComponent(path.split("/")[2] || "");
}

// ms <-> valeur d'un <input type="datetime-local"> (heure locale, à la minute)
function localInput(ms) {
  const d = new Date(ms - new Date(ms).getTimezoneOffset() * MINUTE);
  return d.toISOString().slice(0, 16);
}
