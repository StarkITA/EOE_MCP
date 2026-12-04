// Tooltips for chart marks carrying data-tip (mouse and keyboard focus).
(function () {
  const tip = document.createElement("div");
  tip.id = "tip";
  document.body.appendChild(tip);
  function show(el, x, y) {
    tip.textContent = el.getAttribute("data-tip");
    tip.style.display = "block";
    const w = tip.offsetWidth, h = tip.offsetHeight;
    let left = x + 14, top = y - h - 10;
    if (left + w > window.innerWidth - 8) left = x - w - 14;
    if (top < 8) top = y + 16;
    tip.style.left = left + "px";
    tip.style.top = top + "px";
  }
  document.addEventListener("mousemove", (e) => {
    const el = e.target.closest && e.target.closest("[data-tip]");
    if (el) show(el, e.clientX, e.clientY); else tip.style.display = "none";
  });
  document.addEventListener("focusin", (e) => {
    const el = e.target.closest && e.target.closest("[data-tip]");
    if (!el) return;
    const r = el.getBoundingClientRect();
    show(el, r.left + r.width / 2, r.top);
  });
  document.addEventListener("focusout", () => { tip.style.display = "none"; });
  // Auto-submit filter selects.
  document.querySelectorAll("form.filters select").forEach((s) =>
    s.addEventListener("change", () => s.form.submit()));
  // Autocomplete from a JSON endpoint into the input's datalist.
  document.querySelectorAll("input[data-suggest]").forEach((input) => {
    const list = document.getElementById(input.getAttribute("list"));
    let timer = null, last = "";
    input.addEventListener("input", () => {
      clearTimeout(timer);
      const q = input.value.trim();
      if (q.length < 2 || q === last) return;
      timer = setTimeout(async () => {
        last = q;
        try {
          const r = await fetch(input.dataset.suggest + "?q=" + encodeURIComponent(q),
                                { credentials: "same-origin" });
          if (!r.ok) return;
          const items = await r.json();
          list.replaceChildren(...items.map((it) => {
            const o = document.createElement("option");
            o.value = it.name;
            if (it.activity) o.label = it.activity === "reaction" ? "Reazione" : "Manufacture";
            return o;
          }));
        } catch (e) { /* offline: keep typing by hand */ }
      }, 150);
    });
  });
})();
