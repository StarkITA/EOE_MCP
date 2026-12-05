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
  // Build tree: collapse/expand components, remembered per browser.
  const KEY = "bnode-collapsed";
  const saved = new Set(JSON.parse(localStorage.getItem(KEY) || "[]"));
  function setCollapsed(node, on) {
    node.classList.toggle("collapsed", on);
    const btn = node.querySelector(":scope > .bnode-row .bnode-toggle");
    if (btn) { btn.setAttribute("aria-expanded", String(!on)); btn.textContent = on ? "▸" : "▾"; }
    if (on) saved.add(node.dataset.key); else saved.delete(node.dataset.key);
  }
  function persist() { localStorage.setItem(KEY, JSON.stringify([...saved].slice(-2000))); }
  // Small screens: menu button opens the navigation.
  const topbar = document.querySelector(".topbar");
  const navBtn = topbar && topbar.querySelector(".nav-toggle");
  if (navBtn) navBtn.addEventListener("click", () => {
    const open = topbar.classList.toggle("open");
    navBtn.setAttribute("aria-expanded", String(open));
  });
  function init(root) {
    // Wide tables and charts scroll sideways inside their panel on phones.
    root.querySelectorAll("table, svg.chart").forEach((el) => {
      if (el.parentElement.closest(".table-scroll")) return;
      const wrap = document.createElement("div");
      wrap.className = "table-scroll";
      el.parentNode.insertBefore(wrap, el);
      wrap.appendChild(el);
    });
    // Charts end with the most recent data: show that end first.
    root.querySelectorAll(".table-scroll > svg.chart").forEach((svg) => {
      const wrap = svg.parentElement;
      wrap.scrollLeft = wrap.scrollWidth;
    });
    // Auto-submit filter selects.
    root.querySelectorAll("form.filters select").forEach((s) =>
      s.addEventListener("change", () => s.form.submit()));
    // Inputs saved as soon as they change (e.g. project quantities).
    root.querySelectorAll("input[data-autosubmit]").forEach((input) =>
      input.addEventListener("change", () => {
        // data-autosubmit="empty": an emptied field is saved too (e.g. back to market price)
        if ((input.value || input.dataset.autosubmit === "empty") && input.checkValidity())
          input.form.requestSubmit();
      }));
    root.querySelectorAll("select[data-autosubmit]").forEach((sel) =>
      sel.addEventListener("change", () => { if (sel.value) sel.form.requestSubmit(); }));
    // Autocomplete from a JSON endpoint into the input's datalist.
    root.querySelectorAll("input[data-suggest]").forEach((input) => {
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
    // Build tree: collapse/expand components, remembered per browser.
    root.querySelectorAll(".bnode[data-key]").forEach((node) => {
      if (saved.has(node.dataset.key)) setCollapsed(node, true);
      const btn = node.querySelector(":scope > .bnode-row .bnode-toggle");
      if (btn) btn.addEventListener("click", () => {
        setCollapsed(node, !node.classList.contains("collapsed")); persist();
      });
    });
    root.querySelectorAll("[data-tree]").forEach((b) => b.addEventListener("click", () => {
      const on = b.dataset.tree === "collapse";
      document.querySelectorAll(".bnode[data-key]").forEach((node) => {
        if (node.querySelector(":scope > .bnode-children") && !node.classList.contains("root"))
          setCollapsed(node, on);
        else if (!on) setCollapsed(node, false);
      });
      persist();
    }));
  }
  init(document);

  // data-copy="#id": copy that element's text to the clipboard (e.g. the
  // missing materials in EVE multibuy format); data-done = label shown after.
  document.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-copy]");
    if (!btn) return;
    e.preventDefault();
    const src = document.querySelector(btn.dataset.copy);
    if (!src) return;
    const text = src.value !== undefined ? src.value : src.textContent;
    try {
      await navigator.clipboard.writeText(text);
    } catch (err) {  // no clipboard API (plain http): select and copy
      const ta = document.createElement("textarea");
      ta.value = text; document.body.appendChild(ta); ta.select();
      document.execCommand("copy"); ta.remove();
    }
    if (!btn.dataset.label) btn.dataset.label = btn.textContent;
    btn.textContent = btn.dataset.done || btn.dataset.label;
    setTimeout(() => { btn.textContent = btn.dataset.label; }, 2000);
  });

  // POST forms without a full reload: send in the background, then swap in
  // the page the server answers with (same URL) keeping scroll position and
  // the collapsed tree. A redirect elsewhere navigates as usual; any failure
  // (e.g. the redirect to EVE's login) falls back to a normal submit.
  // data-confirm="question": ask before sending (capture phase, so it runs
  // before the async submit below; the text comes translated from the page).
  document.addEventListener("submit", (e) => {
    const q = e.target.getAttribute("data-confirm");
    if (q && !window.confirm(q)) e.preventDefault();
  }, true);

  document.addEventListener("submit", async (e) => {
    const form = e.target;
    // getAttribute: a control named "action" (our buy/build buttons) shadows form.action.
    if (e.defaultPrevented || (form.getAttribute("method") || "").toLowerCase() !== "post" ||
        form.hasAttribute("data-sync")) return;
    e.preventDefault();
    const btn = e.submitter;
    let data;
    try { data = new FormData(form, btn); } catch (err) { data = new FormData(form); }
    if (btn && btn.name && !data.has(btn.name)) data.append(btn.name, btn.value);
    form.classList.add("busy");
    document.body.classList.add("loading");
    if (btn) btn.disabled = true;
    try {
      const target = new URL(form.getAttribute("action") || location.href, location.href);
      const r = await fetch(target, {
        // file uploads (enctype multipart) go as multipart, the rest url-encoded
        method: "POST", credentials: "same-origin",
        body: form.enctype === "multipart/form-data" ? data : new URLSearchParams(data),
        headers: { "X-Requested-With": "fetch" } });
      const url = new URL(r.url);
      if (url.origin !== location.origin || url.pathname !== location.pathname) {
        location.href = r.url; return;
      }
      const html = await r.text();
      const doc = new DOMParser().parseFromString(html, "text/html");
      const fresh = doc.querySelector("main"), main = document.querySelector("main");
      if (!fresh || !main) {  // error page or other layout: show it as is
        document.open(); document.write(html); document.close(); return;
      }
      const y = window.scrollY;
      main.replaceChildren(...fresh.childNodes);
      document.title = doc.title;
      if (url.search !== location.search) history.replaceState(null, "", url.pathname + url.search + location.hash);
      init(main);
      window.scrollTo(0, y);
      document.body.classList.remove("loading");
    } catch (err) {
      document.body.classList.remove("loading");
      form.classList.remove("busy");
      if (btn) {
        btn.disabled = false;
        if (btn.name) {
          const h = document.createElement("input");
          h.type = "hidden"; h.name = btn.name; h.value = btn.value; form.appendChild(h);
        }
      }
      HTMLFormElement.prototype.submit.call(form);
    }
  });
})();
