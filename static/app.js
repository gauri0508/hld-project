"use strict";

// ---- DOM ------------------------------------------------------------------
const input = document.getElementById("search-input");
const button = document.getElementById("search-button");
const list = document.getElementById("suggestions");
const statusEl = document.getElementById("status");
const resultEl = document.getElementById("result");
const trendingList = document.getElementById("trending-list");
const refreshBtn = document.getElementById("refresh-trending");

const DEBOUNCE_MS = 200;
let debounceTimer = null;
let activeIndex = -1;       // highlighted suggestion for keyboard nav
let suggestions = [];
let requestSeq = 0;         // guards against out-of-order async responses

function currentMode() {
  const checked = document.querySelector('input[name="mode"]:checked');
  return checked ? checked.value : "recency";
}

// ---- Suggestions (debounced) ----------------------------------------------
input.addEventListener("input", () => {
  clearTimeout(debounceTimer);
  // Debounce: avoid one backend call per keystroke.
  debounceTimer = setTimeout(fetchSuggestions, DEBOUNCE_MS);
});

// Re-fetch immediately when the ranking mode is switched, so the basic vs
// recency difference is visible without retyping.
document.querySelectorAll('input[name="mode"]').forEach((radio) => {
  radio.addEventListener("change", fetchSuggestions);
});

async function fetchSuggestions() {
  const q = input.value.trim();
  if (!q) {
    hideSuggestions();
    statusEl.textContent = "";
    return;
  }
  const seq = ++requestSeq;
  statusEl.classList.remove("error");
  statusEl.textContent = "Loading…";
  try {
    const url = `/suggest?q=${encodeURIComponent(q)}&mode=${currentMode()}`;
    const res = await fetch(url);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    if (seq !== requestSeq) return;   // a newer keystroke already fired
    suggestions = data.suggestions || [];
    renderSuggestions();
    statusEl.textContent = suggestions.length
      ? `${suggestions.length} suggestion(s) · cache ${data.cache} · mode ${data.mode}`
      : `No matches · cache ${data.cache}`;
  } catch (err) {
    if (seq !== requestSeq) return;
    hideSuggestions();
    statusEl.classList.add("error");
    statusEl.textContent = `Error fetching suggestions: ${err.message}`;
  }
}

function renderSuggestions() {
  list.innerHTML = "";
  activeIndex = -1;
  if (suggestions.length === 0) {
    hideSuggestions();
    return;
  }
  suggestions.forEach((s, i) => {
    const li = document.createElement("li");
    li.setAttribute("role", "option");
    const label = document.createElement("span");
    label.textContent = s.query;
    const meta = document.createElement("span");
    meta.className = "count";
    meta.textContent = s.count.toLocaleString();
    if (s.recent_count) {
      const r = document.createElement("span");
      r.className = "recent";
      r.textContent = `▲${s.recent_count}`;
      meta.appendChild(r);
    }
    li.appendChild(label);
    li.appendChild(meta);
    li.addEventListener("mousedown", (e) => {
      e.preventDefault();
      input.value = s.query;
      submitSearch();
    });
    list.appendChild(li);
  });
  list.hidden = false;
}

function hideSuggestions() {
  list.hidden = true;
  list.innerHTML = "";
  activeIndex = -1;
}

// ---- Keyboard navigation ---------------------------------------------------
input.addEventListener("keydown", (e) => {
  const items = list.querySelectorAll("li");
  if (e.key === "ArrowDown" && items.length) {
    e.preventDefault();
    activeIndex = (activeIndex + 1) % items.length;
    highlight(items);
  } else if (e.key === "ArrowUp" && items.length) {
    e.preventDefault();
    activeIndex = (activeIndex - 1 + items.length) % items.length;
    highlight(items);
  } else if (e.key === "Enter") {
    if (activeIndex >= 0 && suggestions[activeIndex]) {
      input.value = suggestions[activeIndex].query;
    }
    submitSearch();
  } else if (e.key === "Escape") {
    hideSuggestions();
  }
});

function highlight(items) {
  items.forEach((li, i) => li.classList.toggle("active", i === activeIndex));
}

// ---- Search submission -----------------------------------------------------
button.addEventListener("click", submitSearch);

async function submitSearch() {
  const query = input.value.trim();
  if (!query) return;
  hideSuggestions();
  resultEl.hidden = true;
  statusEl.classList.remove("error");
  statusEl.textContent = "Submitting…";
  try {
    const res = await fetch("/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query }),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    resultEl.hidden = false;
    resultEl.textContent = `Server response: "${data.message}"  (query: ${query})`;
    statusEl.textContent = "";
    // The submitted query is now recorded; refresh trends to show it.
    loadTrending();
  } catch (err) {
    statusEl.classList.add("error");
    statusEl.textContent = `Error submitting search: ${err.message}`;
  }
}

// ---- Trending --------------------------------------------------------------
refreshBtn.addEventListener("click", loadTrending);

async function loadTrending() {
  try {
    const res = await fetch("/trending?n=10");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    const items = data.trending || [];
    trendingList.innerHTML = "";
    if (items.length === 0) {
      const li = document.createElement("li");
      li.className = "muted";
      li.textContent = "No searches yet — submit a few to see trends.";
      trendingList.appendChild(li);
      return;
    }
    items.forEach((t) => {
      const li = document.createElement("li");
      li.textContent = t.query;
      const c = document.createElement("span");
      c.className = "count";
      c.textContent = `(${t.recent_count} recent)`;
      li.appendChild(c);
      trendingList.appendChild(li);
    });
  } catch (err) {
    /* keep the previous list on a transient error */
  }
}

// Hide the dropdown when focus leaves the search area.
document.addEventListener("click", (e) => {
  if (!e.target.closest(".search-wrap")) hideSuggestions();
});

loadTrending();
