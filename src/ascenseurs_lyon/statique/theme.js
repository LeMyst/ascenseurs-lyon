// Interrupteur de thème (soleil / lune). Le site est en thème sombre par défaut ; le thème
// clair, s'il est choisi, est retenu dans le navigateur (clé « theme », valeur « clair »). Le thème est porté par
// <meta name="color-scheme"> ; la feuille de style en déduit la propriété color-scheme.
// Sans JavaScript, l'interrupteur reste masqué et le site s'affiche en thème sombre.
// Même chose sans light-dark() : la feuille de style n'y donne que les couleurs sombres.
(() => {
  const CLE = "theme";
  const meta = document.querySelector('meta[name="color-scheme"]');
  const bouton = document.querySelector(".bouton-theme");
  if (!meta || !bouton || !CSS.supports("color", "light-dark(#000, #fff)")) return;

  // Interrupteur « Thème sombre » : coché en sombre.
  const afficher = () => bouton.setAttribute("aria-checked", String(meta.content !== "light"));
  const appliquer = (theme) => {
    meta.content = theme === "clair" ? "light" : "dark";
    afficher();
  };

  bouton.addEventListener("click", () => {
    const clair = meta.content !== "light";
    appliquer(clair ? "clair" : "sombre");
    try {
      if (clair) localStorage.setItem(CLE, "clair");
      else localStorage.removeItem(CLE);
    } catch {
      // Stockage indisponible : le thème change quand même, pour cette page.
    }
  });

  // Choix fait dans un autre onglet.
  addEventListener("storage", (evenement) => {
    if (evenement.key === CLE || evenement.key === null) appliquer(evenement.newValue);
  });

  afficher();
  bouton.hidden = false;
})();
