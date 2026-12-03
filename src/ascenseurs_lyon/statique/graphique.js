// Infobulle et réticule du graphique d'évolution (amélioration progressive :
// les mêmes valeurs figurent dans le tableau sous le graphique).
(() => {
  for (const cadre of document.querySelectorAll(".cadre-graphique")) {
    const svg = cadre.querySelector("svg");
    const bulle = cadre.querySelector(".infobulle");
    const reticule = svg?.querySelector(".reticule");
    if (!svg || !bulle || !reticule) continue;

    const ligne = (texte) => {
      const element = document.createElement("span");
      element.textContent = texte;
      return element;
    };

    const montrer = (zone) => {
      const x = Number(zone.dataset.x);
      reticule.setAttribute("x1", x);
      reticule.setAttribute("x2", x);
      reticule.style.display = "";
      const titre = document.createElement("strong");
      titre.textContent = zone.dataset.date;
      bulle.replaceChildren(
        titre,
        ligne(`Ascenseurs : ${zone.dataset.ascenseurs}`),
        ligne(`Escaliers mécaniques : ${zone.dataset.escaliers}`),
      );
      bulle.hidden = false;
      const boite = svg.getBoundingClientRect();
      const echelle = boite.width / svg.viewBox.baseVal.width;
      let gauche = x * echelle + 12;
      if (gauche + bulle.offsetWidth > boite.width) gauche = x * echelle - bulle.offsetWidth - 12;
      bulle.style.left = `${Math.max(0, gauche)}px`;
    };

    const cacher = () => {
      bulle.hidden = true;
      reticule.style.display = "none";
    };

    for (const zone of svg.querySelectorAll(".zone")) {
      zone.addEventListener("pointerenter", () => montrer(zone));
    }
    svg.addEventListener("pointerleave", cacher);
    // WCAG 1.4.13 : l'infobulle se ferme avec Échap, sans déplacer le pointeur.
    document.addEventListener("keydown", (evenement) => {
      if (evenement.key === "Escape" && !bulle.hidden) cacher();
    });
  }
})();
