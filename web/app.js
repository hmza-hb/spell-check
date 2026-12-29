/* Levenshtein Automata Spell Checker — Frontend controller (vanilla JS) */

const $ = (id) => document.getElementById(id);

const state = {
  lang: "en",
  k: 2,
  damerau: true,
  useBigrams: false,
  liveCheck: true,
  meta: null,
  lastCheck: null,
  selectedRange: null, // {start, end, text}
  checkSeq: 0,
  debounceTimer: null,
  isComposing: false,
  nfaData: null,
  simPos: 0,
  simTimer: null,
  benchLoaded: false,
  activeNodeKey: null,
};

const AC_EXAMPLES = {
  en: ["compuer", "kowledge", "programing", "enviroment", "architecure"],
  roman_urdu: ["mohabat", "schol", "kita", "qalm", "paan"],
  urdu: ["کتاپ", "دوس", "پاکستا", "کتاب", "مدد"],
};

/* ---------------- API & utilities ---------------- */

async function api(path, method = "GET", body = null, timeoutMs = 45000) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const opts = { method, headers: {}, signal: ctrl.signal };
    if (body !== null) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(path, opts);
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || `HTTP ${res.status}`);
    }
    return data;
  } finally {
    clearTimeout(timer);
  }
}

function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

let toastTimer = null;
function toast(msg) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 2800);
}

function fmtNum(n) {
  if (n === undefined || n === null) return "—";
  return Number(n).toLocaleString();
}

function fmtFreq(f) {
  if (!f) return "prior";
  if (f >= 1e9) return "custom";
  if (f >= 1e6) return (f / 1e6).toFixed(1) + "M";
  if (f >= 1e3) return (f / 1e3).toFixed(1) + "k";
  return String(Math.round(f));
}

function isUrduScript() {
  return state.lang === "urdu";
}

/* ---------------- Caret-safe contenteditable helpers ---------------- */

function extractEditorText() {
  const ed = $("editor");
  // All content is rendered as text nodes and <span class="misspelled"> text nodes,
  // and paste/Enter are intercepted to insert plain text — so textContent preserves
  // exact character offsets. Normalize non-breaking spaces (same 1-char length).
  return ed.textContent.replace(/\u00a0/g, " ");
}

function setEditorText(text) {
  const ed = $("editor");
  ed.replaceChildren(document.createTextNode(text));
}

function insertPlainTextAtCaret(textToInsert) {
  const ed = $("editor");
  const sel = window.getSelection();
  if (!sel || sel.rangeCount === 0 || !ed.contains(sel.anchorNode)) {
    ed.appendChild(document.createTextNode(textToInsert));
    return;
  }
  const range = sel.getRangeAt(0);
  range.deleteContents();
  const node = document.createTextNode(textToInsert);
  range.insertNode(node);
  range.setStartAfter(node);
  range.collapse(true);
  sel.removeAllRanges();
  sel.addRange(range);
}

function getCaretOffset(root) {
  const sel = window.getSelection();
  if (!sel || sel.rangeCount === 0) return null;
  const range = sel.getRangeAt(0);
  if (!root.contains(range.startContainer)) return null;
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
  let pos = 0;
  let node;
  while ((node = walker.nextNode())) {
    if (node === range.startContainer) {
      return pos + range.startOffset;
    }
    pos += node.nodeValue.length;
  }
  if (range.startContainer === root) {
    // Offset is child index; count text length of children before it.
    let p = 0;
    for (let i = 0; i < range.startOffset && i < root.childNodes.length; i++) {
      p += root.childNodes[i].textContent.length;
    }
    return p;
  }
  return pos;
}

function setCaretOffset(root, offset) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
  let pos = 0;
  let node;
  let last = null;
  while ((node = walker.nextNode())) {
    last = node;
    const len = node.nodeValue.length;
    if (pos + len >= offset) {
      const range = document.createRange();
      range.setStart(node, Math.max(0, Math.min(len, offset - pos)));
      range.collapse(true);
      const sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
      return;
    }
    pos += len;
  }
  const range = document.createRange();
  if (last) {
    range.setStart(last, last.nodeValue.length);
  } else {
    range.selectNodeContents(root);
    range.collapse(false);
  }
  range.collapse(true);
  const sel = window.getSelection();
  sel.removeAllRanges();
  sel.addRange(range);
}

function buildEditorDOM(text) {
  const frag = document.createDocumentFragment();
  const tokens = state.lastCheck ? state.lastCheck.tokens : [];
  let cursor = 0;
  for (const t of tokens) {
    if (t.start < cursor || t.end > text.length) continue;
    if (t.start > cursor) {
      frag.appendChild(document.createTextNode(text.slice(cursor, t.start)));
    }
    const isSel = state.selectedRange && state.selectedRange.start === t.start && state.selectedRange.end === t.end;
    if (!t.correct) {
      const span = document.createElement("span");
      span.className = "misspelled" + (isSel ? " selected-word" : "");
      span.dataset.start = String(t.start);
      span.dataset.end = String(t.end);
      span.textContent = text.slice(t.start, t.end);
      frag.appendChild(span);
    } else if (isSel) {
      const span = document.createElement("span");
      span.className = "selected-word";
      span.textContent = text.slice(t.start, t.end);
      frag.appendChild(span);
    } else {
      frag.appendChild(document.createTextNode(text.slice(t.start, t.end)));
    }
    cursor = t.end;
  }
  if (cursor < text.length) {
    frag.appendChild(document.createTextNode(text.slice(cursor)));
  }
  return frag;
}

function renderEditor({ preserveCaret = true, caretOverride = null } = {}) {
  const ed = $("editor");
  const hadFocus = document.activeElement === ed;
  const caret = caretOverride !== null ? caretOverride : preserveCaret ? getCaretOffset(ed) : null;
  const text = extractEditorText();
  ed.replaceChildren(buildEditorDOM(text));
  if (caret !== null && (hadFocus || caretOverride !== null)) {
    ed.focus({ preventScroll: true });
    setCaretOffset(ed, Math.min(caret, text.length));
  }
}

/* ---------------- Spell checking flow ---------------- */

async function checkNow({ immediate = false, caretOverride = null } = {}) {
  clearTimeout(state.debounceTimer);
  const run = async () => {
    const text = extractEditorText();
    const seq = ++state.checkSeq;
    $("editor-status").textContent = "Checking spelling via minimal DFA…";
    try {
      const res = await api("/api/check", "POST", {
        text,
        language: state.lang,
        k: state.k,
        damerau: state.damerau,
        use_bigrams: state.useBigrams && state.lang === "en",
        limit: 8,
      });
      if (seq !== state.checkSeq) return; // stale response
      const currentText = extractEditorText();
      if (currentText !== text && state.liveCheck) {
        // User kept typing while request was in flight; render nothing stale.
        scheduleCheck(80);
        return;
      }
      state.lastCheck = res;
      renderEditor({ preserveCaret: true, caretOverride });
      updateErrorSidebar(res);
      if (state.selectedRange) {
        // Refresh selected token card if it still exists.
        const tok = res.tokens.find(
          (t) => t.start === state.selectedRange.start && t.end === state.selectedRange.end
        ) || findNearestWordToken(res.tokens, state.selectedRange.start);
        if (tok) selectToken(tok, { rerender: false });
      }
      $("editor-status").textContent =
        `Checked in ${res.check_time_ms} ms (DFA lookup + lockstep intersection on ${res.error_count} misspelled word${res.error_count === 1 ? "" : "s"}).`;
    } catch (err) {
      $("editor-status").textContent = "Error: " + err.message;
      toast("Spell check failed: " + err.message);
    }
  };
  if (immediate) {
    await run();
  } else {
    state.debounceTimer = setTimeout(run, 380);
  }
}

function scheduleCheck(delay = 380) {
  clearTimeout(state.debounceTimer);
  state.debounceTimer = setTimeout(() => checkNow({ immediate: true }), delay);
}

function findNearestWordToken(tokens, offset) {
  let best = null;
  let bestDist = Infinity;
  for (const t of tokens) {
    if (t.kind !== "latin" && t.kind !== "urdu") continue;
    const d = offset < t.start ? t.start - offset : offset > t.end ? offset - t.end : 0;
    if (d < bestDist) {
      bestDist = d;
      best = t;
    }
  }
  return best;
}

function updateErrorSidebar(res) {
  const words = res.word_count || 0;
  const errs = res.error_count || 0;
  $("editor-counts").textContent = `${fmtNum(words)} words · ${errs} error${errs === 1 ? "" : "s"}`;
  $("error-count-badge").textContent = String(errs);
  const list = $("error-list");
  const errTokens = res.tokens.filter((t) => !t.correct);
  if (!errTokens.length) {
    list.innerHTML = `<div class="muted-box">✓ No spelling errors found.</div>`;
    return;
  }
  list.innerHTML = "";
  for (const t of errTokens) {
    const row = document.createElement("div");
    row.className = "error-row" + (t.kind === "urdu" ? " urdu" : "");
    const topSug = t.suggestions && t.suggestions.length ? t.suggestions[0].word : "—";
    row.innerHTML = `<span class="err-word">${esc(t.text)}</span><span class="err-arrow">→ ${esc(topSug)}</span>`;
    row.addEventListener("click", () => {
      selectToken(t);
      // Scroll token into view in the editor
      const span = $("editor").querySelector(`span[data-start="${t.start}"]`);
      if (span) span.scrollIntoView({ behavior: "smooth", block: "center" });
    });
    list.appendChild(row);
  }
}

function selectToken(tok, { rerender = true } = {}) {
  state.selectedRange = { start: tok.start, end: tok.end, text: tok.text };
  if (rerender) renderEditor({ preserveCaret: true });

  const badge = $("token-badge");
  const body = $("token-body");
  const isU = tok.kind === "urdu";
  if (tok.correct) {
    badge.className = "badge badge-success";
    badge.textContent = "correct";
    body.innerHTML = `
      <div class="token-word ${isU ? "urdu" : ""}">${esc(tok.text)}</div>
      <p class="meta-text">Found in the minimal dictionary DFA (${esc(state.lang)}). No correction needed.</p>
      <button class="btn btn-xs" id="btn-relookup">Force suggestions</button>
      <div id="force-sug-box"></div>`;
    $("btn-relookup").addEventListener("click", async () => {
      $("btn-relookup").textContent = "Searching…";
      const r = await api("/api/suggest", "POST", {
        word: tok.text, language: state.lang, k: state.k, damerau: state.damerau, limit: 5,
      });
      $("btn-relookup").remove();
      $("force-sug-box").innerHTML = renderSuggestionsList(r.suggestions, isU, tok);
    });
    return;
  }

  badge.className = "badge badge-danger";
  badge.textContent = "misspelled";
  body.innerHTML = `
    <div class="token-word ${isU ? "urdu" : ""}">${esc(tok.text)}</div>
    <div class="meta-text" style="margin-bottom:10px">Lookup took ${tok.time_ms} ms · edit distance ≤ ${state.k}${state.damerau ? " (Damerau)" : " (Levenshtein)"}</div>
    <div id="token-sugg-list">${renderSuggestionsList(tok.suggestions || [], isU, tok)}</div>
    <div class="form-actions" style="margin-top:10px">
      <button class="btn btn-sm" id="btn-add-word">+ Add "${esc(tok.text)}" to dictionary</button>
    </div>`;

  body.querySelectorAll(".sugg-word[data-word]").forEach((el) => {
    el.addEventListener("click", () => applySuggestion(tok, el.dataset.word));
  });
  body.querySelectorAll(".btn-apply-sug").forEach((btn) => {
    btn.addEventListener("click", () => applySuggestion(tok, btn.dataset.word));
  });

  $("btn-add-word").addEventListener("click", async () => {
    try {
      const res = await api("/api/add_word", "POST", { word: tok.text, language: state.lang });
      if (res.ok) {
        toast(`Added "${tok.text}" to ${state.lang} custom dictionary (persisted to disk).`);
        refreshDictStats();
        await checkNow({ immediate: true });
      } else {
        toast("Could not add word: " + (res.error || ""));
      }
    } catch (err) {
      toast("Add word failed: " + err.message);
    }
  });
}

function renderSuggestionsList(sugs, isU, tok) {
  if (!sugs.length) {
    return `<div class="muted-box">No dictionary words within edit distance ${state.k} of this token. Try switching k to 2 or disabling Damerau.</div>`;
  }
  return sugs
    .map((s, i) => {
      const steps = s.steps && s.steps.length ? `<div class="sugg-steps">${esc(s.steps.join(" → "))}</div>` : "";
      return `<div class="sugg-item">
        <div class="sugg-item-top">
          <span class="sugg-word ${isU ? "urdu" : ""}" data-word="${esc(s.word)}" title="Click to apply correction">#${i + 1} ${esc(s.word)}</span>
          <button class="btn btn-xs btn-primary btn-apply-sug" data-word="${esc(s.word)}">Apply</button>
        </div>
        <div class="sugg-meta">
          <span class="badge badge-info">d=${s.distance}</span>
          <span>freq: ${fmtFreq(s.frequency)}</span>
          <span>typing cost: ${s.typing_cost}</span>
          <span>score: ${Number(s.score).toFixed(2)}</span>
        </div>
        ${steps}
      </div>`;
    })
    .join("");
}

async function applySuggestion(tok, replacement) {
  const text = extractEditorText();
  let s = tok.start;
  let e = tok.end;
  if (text.slice(s, e) !== tok.text) {
    const idx = text.indexOf(tok.text);
    if (idx === -1) {
      toast("Text changed — please re-run spell check.");
      return;
    }
    s = idx;
    e = idx + tok.text.length;
  }
  const newText = text.slice(0, s) + replacement + text.slice(e);
  const caretAfter = s + replacement.length;
  setEditorText(newText);
  state.selectedRange = null;
  // Render immediately (clears old underline on this span) then re-check.
  state.lastCheck = null;
  renderEditor({ caretOverride: caretAfter });
  await checkNow({ immediate: true, caretOverride: caretAfter });
}

/* ---------------- Editor event wiring ---------------- */

function wireEditor() {
  const ed = $("editor");

  ed.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      insertPlainTextAtCaret("\n");
    }
  });

  ed.addEventListener("paste", (e) => {
    e.preventDefault();
    const text = (e.clipboardData || window.clipboardData).getData("text/plain");
    insertPlainTextAtCaret(text);
  });

  ed.addEventListener("compositionstart", () => { state.isComposing = true; });
  ed.addEventListener("compositionend", () => {
    state.isComposing = false;
    if (state.liveCheck) scheduleCheck(200);
  });

  ed.addEventListener("input", () => {
    state.selectedRange = null;
    if (state.isComposing) return;
    if (state.liveCheck) {
      $("editor-status").textContent = "Typing… (auto-check on pause)";
      scheduleCheck(420);
    } else {
      $("editor-counts").textContent = "Editing… press “Check spelling”";
    }
  });

  ed.addEventListener("click", (e) => {
    const text = extractEditorText();
    let offset = null;
    if (document.caretRangeFromPoint) {
      const r = document.caretRangeFromPoint(e.clientX, e.clientY);
      if (r && ed.contains(r.startContainer)) {
        // Temporarily compute char offset from this range without altering selection permanently.
        const range = r.cloneRange();
        range.selectNodeContents(ed);
        // Use TreeWalker on point range:
        const walker = document.createTreeWalker(ed, NodeFilter.SHOW_TEXT, null);
        let pos = 0;
        let node;
        let found = false;
        while ((node = walker.nextNode())) {
          if (node === r.startContainer) { pos += r.startOffset; found = true; break; }
          pos += node.nodeValue.length;
        }
        offset = found ? pos : getCaretOffset(ed);
      }
    }
    if (offset === null) offset = getCaretOffset(ed);
    if (offset === null || offset > text.length) return;

    // Prefer an exact misspelled span under cursor, else token containing offset.
    if (state.lastCheck) {
      const tokens = state.lastCheck.tokens;
      let tok = tokens.find((t) => t.start <= offset && offset < t.end);
      if (!tok) tok = findNearestWordToken(tokens, offset);
      if (tok) selectToken(tok, { rerender: false });
      // Refresh just classes for selection highlight without moving caret
      refreshSelectionHighlight();
    }
  });

  ed.addEventListener("blur", () => {
    // Keep selection visible
  });

  $("btn-check").addEventListener("click", () => checkNow({ immediate: true }));
  $("btn-sample").addEventListener("click", () => {
    const sample = state.meta ? state.meta.samples[state.lang] : "";
    setEditorText(sample || "");
    state.selectedRange = null;
    state.lastCheck = null;
    renderEditor({ preserveCaret: false });
    checkNow({ immediate: true });
  });
  $("btn-clear").addEventListener("click", () => {
    setEditorText("");
    state.selectedRange = null;
    state.lastCheck = null;
    renderEditor({ preserveCaret: false });
    updateErrorSidebar({ word_count: 0, error_count: 0, tokens: [] });
    $("token-body").innerHTML = "Click a word in the editor to inspect its spelling and corrections.";
    $("token-badge").className = "badge badge-muted";
    $("token-badge").textContent = "none";
    $("editor-status").textContent = "Cleared. Start typing to check spelling.";
  });
}

function refreshSelectionHighlight() {
  const ed = $("editor");
  ed.querySelectorAll(".selected-word").forEach((el) => el.classList.remove("selected-word"));
  if (!state.selectedRange) return;
  const sel = window.getSelection();
  // Do not move caret; just highlight misspelled spans in place.
  const matches = ed.querySelectorAll(`span[data-start="${state.selectedRange.start}"]`);
  matches.forEach((m) => m.classList.add("selected-word"));
  void sel;
}

/* ---------------- Language & global settings ---------------- */

function applyLanguageUI() {
  const lm = state.meta ? state.meta.languages.find((l) => l.code === state.lang) : null;
  const dir = lm ? lm.direction : isUrduScript() ? "rtl" : "ltr";

  document.querySelectorAll(".lang-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.lang === state.lang);
  });

  const ed = $("editor");
  ed.dir = dir;
  ed.classList.toggle("urdu-editor", isUrduScript());
  ed.setAttribute("lang", state.lang === "en" ? "en" : state.lang === "urdu" ? "ur" : "ur-Latn");

  // Bigram checkbox only active for English (bigram corpus is English).
  const bigramCb = $("opt-bigrams");
  if (state.lang !== "en") {
    bigramCb.checked = false;
    bigramCb.disabled = true;
    $("bigram-chip").classList.add("disabled");
  } else {
    bigramCb.disabled = false;
    bigramCb.checked = state.useBigrams;
    $("bigram-chip").classList.remove("disabled");
  }

  // Urdu input direction/fonts for lookup inputs
  const lookupWord = $("lookup-word");
  const acPrefix = $("ac-prefix");
  for (const inp of [lookupWord, acPrefix, $("nfa-word"), $("nfa-text"), $("trace-word")]) {
    inp.dir = isUrduScript() ? "rtl" : "ltr";
    inp.classList.toggle("urdu-input", isUrduScript());
  }

  // Default sample values for language
  if (state.lang === "en") {
    lookupWord.value = "recieve";
    acPrefix.value = "compuer";
    $("nfa-word").value = "cat";
    $("nfa-text").value = "cats";
    $("trace-word").value = "recieve";
  } else if (state.lang === "roman_urdu") {
    lookupWord.value = "mohabat";
    acPrefix.value = "mohabat";
    $("nfa-word").value = "kitab";
    $("nfa-text").value = "kitaab";
    $("trace-word").value = "mohabat";
  } else {
    lookupWord.value = "کتب";
    acPrefix.value = "کتب";
    $("nfa-word").value = "کتاب";
    $("nfa-text").value = "کتب";
    $("trace-word").value = "کتب";
  }
  renderAcExamples();
  refreshDictStats();
}

function refreshDictStats() {
  if (!state.meta) return;
  const lm = state.meta.languages.find((l) => l.code === state.lang);
  if (!lm) return;
  const s = lm.stats;
  $("dict-stats").textContent =
    `${lm.name}: ${fmtNum(s.word_count)} base words (+${s.custom_word_count} custom) · minimal DFA ${fmtNum(s.dfa_states)} states / ${fmtNum(s.dfa_edges)} edges`;
}

function renderAcExamples() {
  const box = $("ac-examples");
  box.innerHTML = "";
  for (const ex of AC_EXAMPLES[state.lang] || AC_EXAMPLES.en) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "chip";
    b.textContent = ex;
    if (state.lang === "urdu") {
      b.dir = "rtl";
      b.style.fontFamily = "var(--urdu-font)";
      b.style.fontSize = "16px";
    }
    b.addEventListener("click", () => {
      $("ac-prefix").value = ex;
      runAutocomplete();
    });
    box.appendChild(b);
  }
}

function wireGlobalControls() {
  document.querySelectorAll('input[name="k-val"]').forEach((r) => {
    r.addEventListener("change", () => {
      state.k = Number(document.querySelector('input[name="k-val"]:checked').value);
      if (state.lastCheck) checkNow({ immediate: true });
    });
  });

  $("opt-damerau").addEventListener("change", (e) => {
    state.damerau = e.target.checked;
    if (state.lastCheck) checkNow({ immediate: true });
  });

  $("opt-bigrams").addEventListener("change", (e) => {
    state.useBigrams = e.target.checked;
    $("lookup-context-on").checked = state.useBigrams;
    if (state.lastCheck) checkNow({ immediate: true });
  });

  $("opt-live").addEventListener("change", (e) => {
    state.liveCheck = e.target.checked;
  });

  document.querySelectorAll(".lang-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (state.lang === btn.dataset.lang) return;
      state.lang = btn.dataset.lang;
      state.selectedRange = null;
      state.lastCheck = null;
      applyLanguageUI();
      // Load sample text in the new language so the editor is immediately useful.
      setEditorText(state.meta ? state.meta.samples[state.lang] : "");
      renderEditor({ preserveCaret: false });
      $("token-body").innerHTML = "Click a word in the editor to inspect its spelling and corrections.";
      $("token-badge").className = "badge badge-muted";
      $("token-badge").textContent = "none";
      await checkNow({ immediate: true });
      toast(`Switched to ${state.meta.languages.find((l) => l.code === state.lang).name}`);
    });
  });

  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => switchTab(tab.dataset.tab));
  });
}

function switchTab(name) {
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `panel-${name}`));
  if (name === "benchmarks") loadBenchmarks();
}

/* ---------------- Lookup & Autocomplete tab ---------------- */

function wireLookup() {
  $("suggest-form").addEventListener("submit", (e) => {
    e.preventDefault();
    runSuggest();
  });
  $("autocomplete-form").addEventListener("submit", (e) => {
    e.preventDefault();
    runAutocomplete();
  });
}

async function runSuggest() {
  const word = $("lookup-word").value.trim();
  if (!word) return;
  const isU = isUrduScript();
  const box = $("suggest-results");
  box.innerHTML = `<div class="muted-box">Searching automaton…</div>`;
  try {
    const res = await api("/api/suggest", "POST", {
      word,
      language: state.lang,
      k: state.k,
      limit: Number($("lookup-limit").value),
      damerau: state.damerau,
      context_word: $("lookup-context").value.trim() || null,
      use_bigrams: $("lookup-context-on").checked && state.lang === "en",
      use_universal: $("lookup-universal").checked,
    });
    $("suggest-meta").textContent = `${res.query_time_ms} ms · ${res.engine}`;
    let head = `<div style="margin-bottom:12px">Query <strong>${esc(word)}</strong>: ` +
      (res.is_correct
        ? `<span class="badge badge-success">Correct dictionary word</span> <span class="meta-text">(pass "include_correct": true in POST /api/suggest or --include-correct in CLI to rank neighbours anyway)</span>`
        : `<span class="badge badge-danger">Misspelled</span>`) +
      `</div>`;
    let listHtml = renderSuggestionsList(res.suggestions, isU, { text: word });
    box.innerHTML = head + listHtml;

    // Clicking suggestion word -> put into lookup input for chaining, or editor button.
    box.querySelectorAll(".sugg-word[data-word]").forEach((el) => {
      el.addEventListener("click", () => {
        const chosen = el.dataset.word;
        // Replace or append word in editor text.
        const text = extractEditorText();
        const w = $("lookup-word").value.trim();
        const idx = w ? text.toLowerCase().indexOf(w.toLowerCase()) : -1;
        const newText = idx >= 0 ? text.slice(0, idx) + chosen + text.slice(idx + w.length) : (text + " " + chosen).trim();
        setEditorText(newText);
        switchTab("editor");
        state.lastCheck = null;
        renderEditor({ preserveCaret: false });
        checkNow({ immediate: true });
        toast(`Applied "${chosen}" in editor`);
      });
    });
    box.querySelectorAll(".btn-apply-sug").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("lookup-word").value = btn.dataset.word;
        runSuggest();
      });
    });
  } catch (err) {
    box.innerHTML = `<div class="muted-box">Error: ${esc(err.message)}</div>`;
  }
}

async function runAutocomplete() {
  const prefix = $("ac-prefix").value.trim();
  const isU = isUrduScript();
  if (!prefix) {
    $("ac-exact-list").innerHTML = `<li class="muted">Enter a prefix above</li>`;
    $("ac-tol-list").innerHTML = "";
    return;
  }
  try {
    const res = await api("/api/autocomplete", "POST", {
      prefix,
      language: state.lang,
      limit: Number($("ac-limit").value),
      damerau: state.damerau,
    });
    $("ac-exact-time").textContent = `(${res.exact_time_ms} ms)`;
    $("ac-tol-time").textContent = `(${res.tolerant_time_ms} ms)`;
    $("ac-meta").textContent = `${res.exact.length} exact · ${res.tolerant.length} tolerant matches`;

    const fill = (ul, items) => {
      ul.innerHTML = "";
      if (!items.length) {
        const li = document.createElement("li");
        li.style.cursor = "default";
        li.style.fontWeight = "400";
        li.className = "meta-text";
        li.textContent = "No matches";
        ul.appendChild(li);
        return;
      }
      items.forEach((w, i) => {
        const li = document.createElement("li");
        if (isU) li.classList.add("urdu");
        li.innerHTML = `<span>${esc(w)}</span><span class="ac-rank">#${i + 1}</span>`;
        li.title = "Click to use as suggestion lookup";
        li.addEventListener("click", () => {
          $("lookup-word").value = w;
          runSuggest();
          toast(`Loaded "${w}" into Suggestions panel`);
        });
        ul.appendChild(li);
      });
    };
    fill($("ac-exact-list"), res.exact);
    fill($("ac-tol-list"), res.tolerant);
  } catch (err) {
    toast("Autocomplete failed: " + err.message);
  }
}

/* ---------------- Automaton Inspector tab ---------------- */

function wireInspector() {
  $("nfa-form").addEventListener("submit", (e) => {
    e.preventDefault();
    runNfaInspector();
  });
  $("sim-prev").addEventListener("click", () => {
    stopSimPlay();
    setSimPos(Math.max(0, state.simPos - 1));
  });
  $("sim-next").addEventListener("click", () => {
    stopSimPlay();
    if (!state.nfaData) return;
    setSimPos(Math.min(state.nfaData.simulation.length - 1, state.simPos + 1));
  });
  $("sim-slider").addEventListener("input", (e) => {
    stopSimPlay();
    setSimPos(Number(e.target.value));
  });
  $("sim-play").addEventListener("click", () => {
    if (state.simTimer) {
      stopSimPlay();
      return;
    }
    if (!state.nfaData) return;
    if (state.simPos >= state.nfaData.simulation.length - 1) state.simPos = 0;
    $("sim-play").textContent = "⏸ Pause";
    state.simTimer = setInterval(() => {
      if (!state.nfaData || state.simPos >= state.nfaData.simulation.length - 1) {
        stopSimPlay();
        return;
      }
      setSimPos(state.simPos + 1);
    }, 750);
  });

  $("trace-form").addEventListener("submit", (e) => {
    e.preventDefault();
    runTrace();
  });
}

function stopSimPlay() {
  if (state.simTimer) {
    clearInterval(state.simTimer);
    state.simTimer = null;
  }
  $("sim-play").textContent = "▶ Play";
}

async function runNfaInspector() {
  const word = $("nfa-word").value.trim();
  const text = $("nfa-text").value;
  const k = Number($("nfa-k").value);
  if (!word) {
    toast("Enter a target word for the NFA.");
    return;
  }
  stopSimPlay();
  $("nfa-summary").innerHTML = `<div class="stat-card"><div class="stat-label">Building NFA &amp; determinizing…</div></div>`;
  try {
    const data = await api(
      `/api/nfa?word=${encodeURIComponent(word)}&k=${k}&text=${encodeURIComponent(text)}&lang=${encodeURIComponent(state.lang)}`
    );
    state.nfaData = data;
    state.simPos = data.simulation.length - 1; // start at end to show full test result

    const n = data.nfa;
    const d = data.determinized_dfa;
    const p = data.product_intersection;
    const dp = data.dp;
    const acceptNfa = data.nfa_accepts_text;
    const matchBadge = (ok) => (ok ? `<span class="badge badge-success">ACCEPT</span>` : `<span class="badge badge-danger">REJECT</span>`);

    $("nfa-summary").innerHTML = `
      <div class="stat-card"><div class="stat-value">${n.state_count}</div><div class="stat-label">NFA states (i, e) · ${n.edge_count} drawn transitions</div></div>
      <div class="stat-card"><div class="stat-value">${d.state_count}</div><div class="stat-label">Determinized DFA states (${fmtNum(d.edge_count)} transitions)</div></div>
      <div class="stat-card"><div class="stat-value">${acceptNfa ? "Yes" : "No"}</div><div class="stat-label">NFA accepts "${esc(text)}"</div></div>
      <div class="stat-card"><div class="stat-value">${dp.levenshtein_distance} / ${dp.damerau_distance}</div><div class="stat-label">DP distance: Levenshtein / Damerau (OSA)</div></div>
    `;

    drawNfaSvg(data.nfa);

    // Subset list
    const subBox = $("dfa-subsets");
    subBox.innerHTML = "";
    d.states.forEach((s) => {
      const div = document.createElement("div");
      div.className = "subset-item" + (s.final ? " final" : "");
      div.dataset.sid = String(s.id);
      const label = s.subsets.map((x) => `(${x[0]},${x[1]})`).join(" ");
      div.textContent = `q${s.id}${s.final ? " ★" : ""}: ${label}`;
      div.title = s.final ? "Accepting DFA state (contains final NFA state)" : "Non-final DFA state";
      div.addEventListener("click", () => {
        // Jump simulation to first step whose active set equals this subset
        const target = s.subsets.map((x) => x.join(",")).sort().join("|");
        const idx = data.simulation.findIndex(
          (st) => st.active.map((a) => a.join(",")).sort().join("|") === target
        );
        if (idx >= 0) {
          stopSimPlay();
          setSimPos(idx);
        } else {
          toast("This subset DFA state is reachable on other characters not in this test string.");
        }
      });
      subBox.appendChild(div);
    });

    $("product-box").innerHTML =
      `Explicit product automaton intersect_dfas(LevDFA("${esc(word)}", k=${k}), SingleStringDFA("${esc(text)}")):\n` +
      `  • Product reachable states : ${p.state_count}\n` +
      `  • Product transitions      : ${p.edge_count}\n` +
      `  • Product accepting states : ${p.accept_state_count}\n` +
      `  • Product accepts text?    : ${p.accepts_text ? "YES" : "NO"}\n` +
      `  • DFA accepts text?        : ${d.accepts_text ? "YES" : "NO"}  |  NFA accepts text? : ${acceptNfa ? "YES" : "NO"}\n` +
      `  • Exact OSA Damerau dist   : ${dp.damerau_distance} ${state.damerau ? "(matches Damerau mode)" : ""}\n` +
      `Note: For k=${k}, "${esc(text)}" is ${acceptNfa ? "accepted by" : "rejected by"} the Levenshtein NFA/DFA (Levenshtein distance = ${dp.levenshtein_distance}).` +
      (dp.distance_capped_for_display ? "\n(DP table below truncated to 24 chars per string for display.)" : "");

    renderDpTable(data.dp);
    $("sim-slider").max = String(data.simulation.length - 1);
    setSimPos(state.simPos);
  } catch (err) {
    $("nfa-summary").innerHTML = `<div class="banner banner-warn">Error: ${esc(err.message)}</div>`;
  }
}

function drawNfaSvg(nfa) {
  const colGap = 132;
  const rowGap = 104;
  const leftPad = 86;
  const topPad = 58;
  const width = leftPad + nfa.n * colGap + 90;
  const height = topPad + nfa.k * rowGap + 62;
  const posOf = (i, e) => [leftPad + i * colGap, topPad + e * rowGap];

  const colors = { epsilon: "#94a3b8", insert: "#f59e0b", sub: "#3b82f6", match: "#10b981" };

  let defs = `<defs>`;
  for (const [kind, color] of Object.entries(colors)) {
    defs += `<marker id="arr-${kind}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
      <path d="M 0 1 L 9 5 L 0 9 z" fill="${color}" />
    </marker>`;
  }
  defs += `</defs>`;

  let grid = "";
  // Column guide lines and character labels between columns
  for (let i = 0; i <= nfa.n; i++) {
    const [x] = posOf(i, 0);
    grid += `<line x1="${x}" y1="${topPad - 24}" x2="${x}" y2="${height - 26}" stroke="#eef2f7" stroke-width="1" />`;
    grid += `<text x="${x}" y="${topPad - 32}" text-anchor="middle" font-size="11" font-weight="700" fill="#64748b">i = ${i}</text>`;
    if (i < nfa.n) {
      grid += `<text x="${x + colGap / 2}" y="${topPad - 44}" text-anchor="middle" font-size="12" font-family="monospace" fill="#4f46e5">'${esc(nfa.word[i])}'</text>`;
    }
  }
  for (let e = 0; e <= nfa.k; e++) {
    const [, y] = posOf(0, e);
    grid += `<text x="22" y="${y + 4}" font-size="11" font-weight="700" fill="#64748b">e=${e}</text>`;
    void y;
  }

  // Edges: offset parallel non-epsilon & epsilon curves
  let edgesSvg = "";
  const rNode = 21;
  for (const ed of nfa.edges) {
    const [i0, e0] = ed.from.split(",").map(Number);
    const [i1, e1] = ed.to.split(",").map(Number);
    const [x0, y0] = posOf(i0, e0);
    const [x1, y1] = posOf(i1, e1);
    const dx = x1 - x0;
    const dy = y1 - y0;
    const dist = Math.hypot(dx, dy) || 1;
    // Trim to circle boundary
    const sx = x0 + (dx / dist) * (rNode + 1);
    const sy = y0 + (dy / dist) * (rNode + 1);
    const ex = x1 - (dx / dist) * (rNode + 7);
    const ey = y1 - (dy / dist) * (rNode + 7);

    let cx, cy;
    if (ed.kind === "epsilon") {
      // bow downward-right so diagonal sub edge above is separate
      cx = (sx + ex) / 2 - dy * 0.32 + 18;
      cy = (sy + ey) / 2 + dx * 0.22 + 16;
    } else if (ed.kind === "insert") {
      cx = sx + 34;
      cy = (sy + ey) / 2;
    } else if (ed.kind === "sub") {
      cx = (sx + ex) / 2 - dy * 0.25 - 6;
      cy = (sy + ey) / 2 + dx * 0.22 - 12;
    } else {
      // match: bow slightly upward
      cx = (sx + ex) / 2;
      cy = (sy + ey) / 2 - 22;
    }

    // Quadratic bezier label position at t=0.5: 0.25*P0 + 0.5*C + 0.25*P2
    const lx = 0.25 * sx + 0.5 * cx + 0.25 * ex;
    const ly = 0.25 * sy + 0.5 * cy + 0.25 * ey;
    const color = colors[ed.kind] || "#64748b";
    const dash = ed.kind === "epsilon" ? `stroke-dasharray="5,4"` : "";
    const labelBgW = Math.max(16, ed.label.length * 6.5 + 6);
    edgesSvg += `<path d="M ${sx} ${sy} Q ${cx} ${cy} ${ex} ${ey}" fill="none" stroke="${color}" stroke-width="${ed.kind === "match" ? 2.2 : 1.8}" ${dash} marker-end="url(#arr-${ed.kind})" opacity="0.9" />`;
    edgesSvg += `<rect x="${lx - labelBgW / 2}" y="${ly - 9}" width="${labelBgW}" height="15" rx="3" fill="#fcfcfd" opacity="0.92" />`;
    edgesSvg += `<text x="${lx}" y="${ly + 3}" text-anchor="middle" font-size="10" font-family="monospace" fill="${ed.kind === "epsilon" ? "#64748b" : "#334155"}">${esc(ed.label)}</text>`;
  }

  let nodesSvg = "";
  for (const nd of nfa.nodes) {
    const [x, y] = posOf(nd.i, nd.e);
    const key = `${nd.i},${nd.e}`;
    const finalRing = nd.final ? `<circle cx="${x}" cy="${y}" r="${rNode + 5}" fill="none" stroke="#6366f1" stroke-width="1.6" />` : "";
    const startArrow = nd.start
      ? `<path d="M ${x - 44} ${y} L ${x - rNode - 5} ${y}" stroke="#4f46e5" stroke-width="2.2" marker-end="url(#arr-match)" />`
      : "";
    nodesSvg += `<g id="svgnode-${key}" data-key="${key}" style="cursor:pointer">
      ${startArrow}
      ${finalRing}
      <circle class="node-circle" cx="${x}" cy="${y}" r="${rNode}" fill="#ffffff" stroke="#64748b" stroke-width="1.6" />
      <text class="node-text" x="${x}" y="${y + 3.5}" text-anchor="middle" font-size="10.5" font-weight="700" fill="#1e293b" pointer-events="none">${nd.i},${nd.e}</text>
    </g>`;
  }

  $("nfa-svg-container").innerHTML =
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} ${height}" width="${width}" height="${height}" style="max-width:100%;height:auto;display:block">${defs}${grid}${edgesSvg}${nodesSvg}</svg>`;

  // Clicking a node highlights it
  $("nfa-svg-container").querySelectorAll("g[data-key]").forEach((g) => {
    g.addEventListener("click", () => {
      const key = g.dataset.key;
      state.activeNodeKey = state.activeNodeKey === key ? null : key;
      const sim = state.nfaData.simulation[state.simPos];
      updateSvgHighlights(sim);
    });
  });
}

function setSimPos(pos) {
  if (!state.nfaData) return;
  const sim = state.nfaData.simulation;
  state.simPos = Math.max(0, Math.min(sim.length - 1, pos));
  $("sim-slider").value = String(state.simPos);
  const step = sim[state.simPos];
  updateSvgHighlights(step);

  const text = $("nfa-text").value;
  const consumed = text.slice(0, state.simPos);
  const status = step.accept ? "ACCEPTS ✓" : "not accepting";
  $("sim-label").textContent =
    `pos ${state.simPos}/${sim.length - 1} · consumed "${consumed}"` +
    (step.char ? ` (next: '${step.char}')` : "") +
    ` · ${step.active.length} active state${step.active.length === 1 ? "" : "s"} · ${status}`;

  $("sim-active-box").textContent =
    `After reading "${consumed}":\n` +
    `Active NFA states = { ${step.active.map((a) => `(${a[0]},${a[1]})`).join(", ")} }\n` +
    `Final NFA states  = { ${state.nfaData.nfa.nodes.filter((n) => n.final).map((n) => `(${n.i},${n.e})`).join(", ")} }\n` +
    `State-set intersects finals? ${step.accept ? "YES → accepting" : "NO"}`;

  // Highlight matching subset DFA state in subset list
  const activeSorted = step.active.map((a) => a.join(",")).sort().join("|");
  document.querySelectorAll("#dfa-subsets .subset-item").forEach((el) => {
    const txt = el.textContent;
    const body = txt.includes(": ") ? txt.split(": ")[1] : "";
    const pairs = body.match(/\(\d+,\d+\)/g) || [];
    const subSorted = pairs.map((s) => s.slice(1, -1)).sort().join("|");
    if (subSorted === activeSorted) {
      el.style.outline = "2px solid #f59e0b";
      el.style.fontWeight = "700";
    } else {
      el.style.outline = "none";
      el.style.fontWeight = "400";
    }
  });
}

function updateSvgHighlights(step) {
  if (!step) return;
  const activeSet = new Set(step.active.map((a) => `${a[0]},${a[1]}`));
  document.querySelectorAll("#nfa-svg-container g[data-key]").forEach((g) => {
    const key = g.dataset.key;
    const circle = g.querySelector(".node-circle");
    const isActive = activeSet.has(key);
    const isSelected = state.activeNodeKey === key;
    if (isActive) {
      circle.setAttribute("fill", step.accept && key.startsWith(String(state.nfaData.nfa.n) + ",") ? "#a7f3d0" : "#fde68a");
      circle.setAttribute("stroke", "#d97706");
      circle.setAttribute("stroke-width", "2.6");
    } else {
      circle.setAttribute("fill", "#ffffff");
      circle.setAttribute("stroke", isSelected ? "#4f46e5" : "#64748b");
      circle.setAttribute("stroke-width", isSelected ? "2.8" : "1.6");
    }
  });
}

function renderDpTable(dp) {
  const wrap = $("dp-table-wrap");
  if (!dp.table || !dp.table.length) {
    wrap.innerHTML = `<div class="muted-box">Enter both a target word and a test string to view the DP table.</div>`;
    return;
  }
  let html = `<table class="dp-table"><thead><tr><th>text \\ target</th>`;
  for (const c of dp.col_labels) html += `<th>${esc(c)}</th>`;
  html += `</tr></thead><tbody>`;
  dp.table.forEach((row, i) => {
    html += `<tr><th>${esc(dp.row_labels[i])}</th>`;
    row.forEach((val, j) => {
      const last = i === dp.table.length - 1 && j === row.length - 1;
      html += `<td class="${last ? "dp-final" : ""}">${val}</td>`;
    });
    html += `</tr>`;
  });
  html += `</tbody></table>`;
  wrap.innerHTML = html;
}

async function runTrace() {
  const word = $("trace-word").value.trim();
  if (!word) return;
  const universal = $("trace-universal").checked;
  const out = $("trace-output");
  out.innerHTML = `<div class="muted-box">Tracing lockstep intersection…</div>`;
  try {
    const params = new URLSearchParams({
      word,
      k: String(state.k),
      damerau: state.damerau ? "1" : "0",
      universal: universal ? "1" : "0",
      lang: state.lang,
      bigrams: state.useBigrams && state.lang === "en" ? "1" : "0",
    });
    const t = await api(`/api/trace?${params.toString()}`);
    const ex = t.explicit_nfa_dfa;
    const pctVisited = (100 * t.visited_dfa_states / t.dictionary_total_states).toFixed(2);
    const pruningFactor = t.lockstep_transitions_examined
      ? (t.brute_force_estimated_char_comparisons / t.lockstep_transitions_examined).toFixed(1)
      : "∞";

    out.innerHTML = `
      <div class="stat-cards" style="margin-top:12px">
        <div class="stat-card"><div class="stat-value">${t.retrieval_ms} ms</div><div class="stat-label">Candidate retrieval (intersection)</div></div>
        <div class="stat-card"><div class="stat-value">${t.suggest_ms} ms</div><div class="stat-label">End-to-end ranked suggestions</div></div>
        <div class="stat-card"><div class="stat-value">${fmtNum(t.candidate_count)}</div><div class="stat-label">Candidate dictionary words found</div></div>
        <div class="stat-card"><div class="stat-value">${pruningFactor}×</div><div class="stat-label">DP-cell reduction vs brute force</div></div>
      </div>

      <div class="two-col">
        <div>
          <h4 class="section-title">Lockstep walk vs full dictionary scan</h4>
          <table class="data-table">
            <tbody>
              <tr><td>Dictionary minimal DFA states (total)</td><td class="num">${fmtNum(t.dictionary_total_states)}</td></tr>
              <tr><td>Dictionary DFA states visited in lockstep</td><td class="num"><strong>${fmtNum(t.visited_dfa_states)}</strong> (${pctVisited}%)</td></tr>
              <tr><td>(DFA state, Lev row) pairs visited</td><td class="num">${fmtNum(t.visited_dfa_lev_pairs)}</td></tr>
              <tr><td>Lockstep transitions examined</td><td class="num">${fmtNum(t.lockstep_transitions_examined)}</td></tr>
              <tr><td>Branches pruned by Levenshtein bound</td><td class="num">${fmtNum(t.pruned_by_levenshtein)}</td></tr>
              <tr><td>Estimated brute-force DP cells (all dictionary words)</td><td class="num">${fmtNum(t.brute_force_estimated_char_comparisons)}</td></tr>
              <tr><td>Levenshtein row states materialized</td><td class="num">${fmtNum(t.levenshtein_states_materialized)}</td></tr>
            </tbody>
          </table>
          <div style="margin-top:12px">
            <div class="meta-text" style="margin-bottom:4px">Fraction of DFA states explored (visited ${pctVisited}% — the rest are pruned without computing DP):</div>
            <div class="bar-track"><div class="bar-fill success" style="width:${Math.min(100, Number(pctVisited))}%"></div></div>
          </div>
        </div>
        <div>
          <h4 class="section-title">Explicit LevenshteinNFA → determinize() sizes</h4>
          <table class="data-table">
            <tbody>
              <tr><td>NFA states (i, e) for this word</td><td class="num">${ex.nfa_states}</td></tr>
              <tr><td>NFA char + ε transitions</td><td class="num">${fmtNum(ex.nfa_transitions_plus_epsilon)}</td></tr>
              <tr><td>Subset-construction DFA states</td><td class="num"><strong>${ex.determinized_dfa_states}</strong></td></tr>
              <tr><td>Subset-construction DFA transitions</td><td class="num">${fmtNum(ex.determinized_dfa_transitions)}</td></tr>
            </tbody>
          </table>
          <p class="meta-text" style="margin-top:10px">For Damerau mode, exact OSA decomposition searches disjoint adjacent transpositions plus Levenshtein budgets; DFA-state counts above are for pure Levenshtein NFA determinization. Universal mode compiles from the shared pre-built ULA graph.</p>
          <h4 style="font-size:13px;margin:10px 0 6px">Sample candidate words (by distance)</h4>
          <div class="chip-row">${t.candidates_sample.slice(0, 16).map(([w, d]) => `<span class="chip">${esc(w)} <small>d=${d}</small></span>`).join("") || '<span class="meta-text">none</span>'}</div>
        </div>
      </div>
      <h4 class="section-title">Ranked suggestions from this trace</h4>
      ${renderSuggestionsList(t.suggestions, isUrduScript(), { text: word })}
    `;
  } catch (err) {
    out.innerHTML = `<div class="banner banner-warn">Trace failed: ${esc(err.message)}</div>`;
  }
}

/* ---------------- Benchmarks dashboard ---------------- */

function barRow(label, valuePct, textValue, cls = "") {
  const w = Math.max(0, Math.min(100, valuePct));
  return `<div style="margin-bottom:8px">
    <div style="display:flex;justify-content:space-between;font-size:12.5px;margin-bottom:3px">
      <span>${label}</span><strong>${textValue}</strong>
    </div>
    <div class="bar-track"><div class="bar-fill ${cls}" style="width:${w}%"></div></div>
  </div>`;
}

async function loadBenchmarks(force = false) {
  if (state.benchLoaded && !force) return;
  try {
    const data = await api("/api/benchmarks");
    state.benchLoaded = true;
    if (data.quick) renderQuickBench(data.quick);

    const box = $("bench-content");
    if (!data.available) {
      $("bench-generated").textContent =
        "Full benchmark results (benchmark_results/results.json) are not on disk yet. Run `python3 -m spellcheck.benchmark` or use the live mini-benchmark.";
      box.innerHTML = `<div class="card"><div class="banner banner-warn">Full benchmark report not generated yet. Click “Run live mini-benchmark” above to run a real 40-query evaluation on the full 131,194-word dictionary right now, or run <code>python3 -m spellcheck.benchmark --processes 7</code> in a terminal.</div></div>`;
      return;
    }

    const r = data.results;
    $("bench-generated").textContent =
      `Full benchmark generated ${r.generated_at} from benchmark_results/results.json · ${fmtNum(r.dictionary.word_count)} English words · ${fmtNum(r.dictionary.dfa_states)} DFA states`;

    let html = "";

    // 1. Memory
    const m = r.memory;
    html += `<div class="card">
      <div class="card-head"><h2>1. Dictionary Memory: Plain Trie vs Minimal DFA</h2><span class="tag">Required evaluation #3 · ${fmtNum(m.word_count)} words</span></div>
      <div class="two-col">
        <div>
          <table class="data-table">
            <thead><tr><th>Structure</th><th class="num">States</th><th class="num">Edges</th><th class="num">Python MB</th><th class="num">Compact KB</th></tr></thead>
            <tbody>
              <tr><td>Plain Trie</td><td class="num">${fmtNum(m.trie.states)}</td><td class="num">${fmtNum(m.trie.edges)}</td><td class="num">${m.trie.python_memory_mb}</td><td class="num">${m.trie.compact_estimate_kb}</td></tr>
              <tr><td><strong>Minimal DFA (Daciuk)</strong></td><td class="num"><strong>${fmtNum(m.minimal_dfa_daciuk.states)}</strong></td><td class="num">${fmtNum(m.minimal_dfa_daciuk.edges)}</td><td class="num"><strong>${m.minimal_dfa_daciuk.python_memory_mb}</strong></td><td class="num">${m.minimal_dfa_daciuk.compact_estimate_kb}</td></tr>
            </tbody>
          </table>
          <p class="meta-text" style="margin-top:8px">Bottom-up trie minimization (<code>trie_to_dfa</code>) produced <strong>${fmtNum(m.trie_to_dfa.states)}</strong> states — identical state count to Daciuk: <code>${m.both_methods_produce_same_minimal_state_count}</code>. Build times: trie ${m.trie.build_seconds}s, Daciuk ${m.minimal_dfa_daciuk.build_seconds}s.</p>
        </div>
        <div>
          ${barRow("State reduction (Daciuk vs Trie)", m.state_reduction_pct, `${m.state_reduction_pct}% fewer states`, "success")}
          ${barRow("Edge reduction", m.edge_reduction_pct, `${m.edge_reduction_pct}% fewer edges`, "success")}
          ${barRow("Python object memory reduction", m.python_memory_reduction_pct, `${m.python_memory_reduction_pct}% less RAM`, "success")}
          ${barRow("Compact array size reduction", m.compact_size_reduction_pct, `${m.compact_size_reduction_pct}% smaller`, "success")}
        </div>
      </div>
    </div>`;

    // 2. Speed
    const bf = r.brute_force;
    if (bf && Object.keys(bf).length) {
      html += `<div class="card">
        <div class="card-head"><h2>2. Time per Query vs Brute-Force DP (1,000 Real Misspellings)</h2><span class="tag">Required evaluation #1</span></div>
        <div class="banner">Brute-force full-DP scan over ${fmtNum(bf.dictionary_words_per_query)} words: <strong>${bf.cpu_ms_per_query_single_core_equivalent} ms/query</strong> single-core CPU time (${bf.total_cpu_seconds}s total CPU across ${bf.queries_measured} queries; parallel wall ${bf.wall_ms_per_query_parallel} ms/query on ${bf.processes} processes).</div>`;
      for (const [key, v] of Object.entries(r.timing)) {
        const t = v.automaton_retrieval_ms;
        const end = v.automaton_end_to_end_suggest_ms;
        html += `<h4 class="section-title" style="margin-top:14px">${key} — retrieval mean ${t.mean_ms} ms (median ${t.median_ms} ms, p95 ${t.p95_ms} ms) → <strong>${v.speedup_vs_bruteforce_cpu_retrieval}× speedup</strong></h4>`;
        html += `<div style="margin-bottom:10px">
          <div class="meta-text" style="margin-bottom:4px">Brute-force DP CPU: ${bf.cpu_ms_per_query_single_core_equivalent} ms/query vs automaton retrieval ${t.mean_ms} ms/query (end-to-end Top-5 suggest incl. ranking: ${end.mean_ms} ms/query, ${v.speedup_vs_bruteforce_cpu_end_to_end}× faster). Bar below uses log scale so both bars are visible:</div>
          <div class="bar-track"><div class="bar-fill danger" style="width:100%"></div></div>
          <div class="bar-track" style="margin-top:4px"><div class="bar-fill success" style="width:${Math.max(0.8, Math.min(100, 100 * Math.log10(Math.max(1, t.mean_ms)) / Math.log10(bf.cpu_ms_per_query_single_core_equivalent)))}%"></div></div>
        </div>`;
      }
      const ver = bf.exact_candidate_set_verification || {};
      for (const [k, vv] of Object.entries(ver)) {
        html += `<p class="meta-text">Exactness check (${k}): automaton candidate set equals brute-force DP candidate set on <strong>${vv.exact_match_count}/${vv.queries_checked}</strong> queries (${vv.pct}%).</p>`;
      }
      html += `</div>`;
    }

    // 3. Accuracy
    html += `<div class="card">
      <div class="card-head"><h2>3. Top-1 and Top-5 Accuracy on 1,000 Real Misspellings</h2><span class="tag">Required evaluation #2</span></div>
      <div class="table-wrap"><table class="data-table">
        <thead><tr><th>Mode</th><th class="num">Top-1</th><th class="num">Top-5</th><th class="num">Recall ceiling (target within k)</th><th class="num">Conditional Top-1</th><th class="num">Conditional Top-5</th></tr></thead>
        <tbody>`;
    for (const [key, a] of Object.entries(r.accuracy)) {
      html += `<tr><td><strong>${key}</strong></td><td class="num">${a.top1_pct}%</td><td class="num">${a.top5_pct}%</td><td class="num">${a.candidate_recall_ceiling_pct}%</td><td class="num">${a.conditional_top1_given_target_in_k_pct}%</td><td class="num">${a.conditional_top5_given_target_in_k_pct}%</td></tr>`;
    }
    html += `</tbody></table></div>`;
    for (const [key, a] of Object.entries(r.accuracy)) {
      html += `<div style="margin-top:12px"><h4 style="margin:0 0 8px;font-size:13.5px">${key}</h4>`;
      html += barRow("Top-1 accuracy", a.top1_pct, `${a.top1_pct}%`, "");
      html += barRow("Top-5 accuracy", a.top5_pct, `${a.top5_pct}%`, "");
      html += barRow("Conditional Top-5 (given target within k)", a.conditional_top5_given_target_in_k_pct, `${a.conditional_top5_given_target_in_k_pct}%`, "success");
      html += `</div>`;
    }
    html += `<p class="meta-text" style="margin-top:12px">False-positive rate on 1,000 correct dictionary words: <strong>${r.false_positive_rate_clean_words_pct}%</strong>. Overall Top-1/Top-5 is bounded by the share of misspellings whose labelled correction is within edit distance k (real misspellings include phonetic guesses with distance 4–12+).</p>
    </div>`;

    // 4. Stretch goals
    const sg = r.stretch_goals;
    html += `<div class="card">
      <div class="card-head"><h2>4. Stretch Goals Evaluation</h2><span class="tag">Universal automaton · Bigram context · Autocomplete</span></div>
      <h4 class="section-title">4.1 Universal Levenshtein Automaton (built once, reused)</h4>
      <div class="table-wrap"><table class="data-table">
        <thead><tr><th>k</th><th class="num">ULA abstract states / edges</th><th class="num">Built once (ms)</th><th class="num">Identical candidate sets</th><th class="num">ULA compile+intersect (ms)</th><th class="num">Per-word NFA determinize (ms, avg states)</th></tr></thead>
        <tbody>`;
    for (const [k, u] of Object.entries(sg.universal_automaton)) {
      html += `<tr><td>${k}</td><td class="num">${u.abstract_universal_graph_states} / ${u.abstract_universal_graph_edges}</td><td class="num">${u.universal_built_once_ms}</td><td class="num">${u.identical_candidate_sets_to_standard_pct}%</td><td class="num">${u.ula_compile_and_intersect_mean_ms}</td><td class="num">${u.per_word_nfa_determinize_mean_ms} (${u.per_word_nfa_determinize_avg_states})</td></tr>`;
    }
    html += `</tbody></table></div>`;

    const c = sg.context_aware_ranking;
    html += `<h4 class="section-title">4.2 Context-Aware Ranking (Bigram Model, ${c.test_cases} contextual misspellings)</h4>
      <div class="two-col">
        <div>
          ${barRow("Top-1 without context", c.without_context.top1_pct, `${c.without_context.top1_pct}%`)}
          ${barRow("Top-1 with bigram context", c.with_bigram_context.top1_pct, `${c.with_bigram_context.top1_pct}% (+${c.top1_improvement_points} pts)`, "success")}
          ${barRow("Top-5 without context", c.without_context.top5_pct, `${c.without_context.top5_pct}%`)}
          ${barRow("Top-5 with bigram context", c.with_bigram_context.top5_pct, `${c.with_bigram_context.top5_pct}%`, "success")}
        </div>
        <div><div class="mono-box">${c.examples.slice(0, 6).map((ex) => `"${ex.context} [${ex.misspelling}]" → target "${ex.target}"\n  no context : ${ex.without_context_top3.join(", ")}\n  bigram ctx : ${ex.with_context_top3.join(", ")}`).join("\n\n")}</div></div>
      </div>`;

    const a = sg.autocomplete;
    html += `<h4 class="section-title">4.3 Autocomplete (Exact and Error-Tolerant, ${a.test_words} test words)</h4>
      <div class="two-col">
        <div>
          ${barRow("Exact 3-char prefix Top-5", a.exact_prefix_3char_top5_pct, `${a.exact_prefix_3char_top5_pct}%`)}
          ${barRow("Exact 3-char prefix Top-8", a.exact_prefix_3char_top8_pct, `${a.exact_prefix_3char_top8_pct}%`)}
          ${a.clean_protocol_prefix_top8_pct !== undefined ? barRow("Clean protocol prefix Top-8 (no typo reference)", a.clean_protocol_prefix_top8_pct, `${a.clean_protocol_prefix_top8_pct}%`) : ""}
          ${barRow("Typo in prefix — plain autocomplete Top-8", a.typo_in_prefix_plain_autocomplete_top8_pct, `${a.typo_in_prefix_plain_autocomplete_top8_pct}%`, "danger")}
          ${a.typo_in_prefix_tolerant_autocomplete_top5_pct !== undefined ? barRow("Typo in prefix — typo-tolerant Top-5", a.typo_in_prefix_tolerant_autocomplete_top5_pct, `${a.typo_in_prefix_tolerant_autocomplete_top5_pct}%`, "success") : ""}
          ${barRow("Typo in prefix — typo-tolerant Top-8", a.typo_in_prefix_tolerant_autocomplete_top8_pct, `${a.typo_in_prefix_tolerant_autocomplete_top8_pct}%`, "success")}
          <p class="meta-text">Mean latency: plain ${a.plain_autocomplete_mean_ms ?? "—"} ms/query · typo-tolerant ${a.tolerant_autocomplete_mean_ms ?? "—"} ms/query</p>
        </div>
        <div class="mono-box">${a.examples.map((ex) => `"${ex.typed}" → ${ex.completions.join(", ")}`).join("\n")}</div>
      </div>`;

    if (r.second_languages) {
      html += `<h4 class="section-title">4.4 Second Language Dictionaries</h4><div class="table-wrap"><table class="data-table">
        <thead><tr><th>Language</th><th class="num">Words</th><th class="num">Minimal DFA states</th><th class="num">Minimal DFA edges</th></tr></thead><tbody>`;
      for (const [code, st] of Object.entries(r.second_languages)) {
        html += `<tr><td>${esc(code)}</td><td class="num">${fmtNum(st.word_count)}</td><td class="num">${fmtNum(st.dfa_states)}</td><td class="num">${fmtNum(st.dfa_edges)}</td></tr>`;
      }
      html += `</tbody></table></div>`;
    }
    html += `</div>`;

    box.innerHTML = html;
  } catch (err) {
    $("bench-content").innerHTML = `<div class="card muted-box">Failed to load benchmarks: ${esc(err.message)}</div>`;
  }
}

function renderQuickBench(q) {
  const box = $("quick-bench-box");
  let html = `<div class="card">
    <div class="card-head">
      <h2>Live Mini-Benchmark Result</h2>
      <span class="tag">Generated ${esc(q.generated_at)} · ${q.queries} real misspellings</span>
    </div>
    <div class="banner">Brute-force DP on all ${fmtNum(q.dictionary_words)} dictionary words per query: <strong>${q.brute_force_cpu_ms_per_query} ms/query</strong> single-core CPU (${q.brute_force_wall_seconds_parallel}s parallel wall on ${q.processes} processes).</div>
    <div class="table-wrap"><table class="data-table">
      <thead><tr><th>Mode</th><th class="num">Automaton retrieval (ms/query)</th><th class="num">Speedup vs brute-force CPU</th><th class="num">Top-1 (this sample)</th><th class="num">Top-5 (this sample)</th></tr></thead>
      <tbody>`;
  for (const [key, t] of Object.entries(q.timing)) {
    const a = q.accuracy[key] || {};
    html += `<tr><td>${key}</td><td class="num">${t.mean_ms}</td><td class="num"><strong>${t.speedup}×</strong></td><td class="num">${a.top1_pct}%</td><td class="num">${a.top5_pct}%</td></tr>`;
  }
  html += `</tbody></table></div></div>`;
  box.innerHTML = html;
}

function wireBenchmarks() {
  $("btn-refresh-bench").addEventListener("click", () => loadBenchmarks(true));
  $("btn-quick-bench").addEventListener("click", async () => {
    const btn = $("btn-quick-bench");
    btn.disabled = true;
    const original = btn.innerHTML;
    btn.innerHTML = `<span class="spinner"></span>Running brute-force DP + automaton…`;
    const box = $("quick-bench-box");
    box.innerHTML = `<div class="card"><div class="banner">Running a live benchmark on the full 131,194-word dictionary: brute-force DP for ~40 real misspellings (parallel worker processes) + memory comparison + automaton timings. This takes roughly 20–45 seconds — please keep this tab open…</div></div>`;
    try {
      const res = await api("/api/benchmarks/quick", "POST", { queries: 40 }, 300000);
      renderQuickBench(res.quick);
      toast("Live mini-benchmark complete!");
    } catch (err) {
      box.innerHTML = `<div class="card"><div class="banner banner-warn">Live benchmark failed: ${esc(err.message)}</div></div>`;
    } finally {
      btn.disabled = false;
      btn.innerHTML = original;
    }
  });
}

/* ---------------- Health check & boot ---------------- */

async function pollHealth() {
  try {
    const h = await api("/api/health", "GET", null, 8000);
    const pill = $("health-pill");
    pill.className = "pill pill-ok";
    pill.textContent = `● Online · v${h.version}`;
  } catch {
    $("health-pill").className = "pill pill-muted";
    $("health-pill").textContent = "● Server unreachable";
  }
}

async function boot() {
  wireEditor();
  wireGlobalControls();
  wireLookup();
  wireInspector();
  wireBenchmarks();

  try {
    state.meta = await api("/api/meta");
    applyLanguageUI();
    const sample = state.meta.samples[state.lang] || "";
    setEditorText(sample);
    renderEditor({ preserveCaret: false });
    await checkNow({ immediate: true });
  } catch (err) {
    $("editor-status").textContent = "Failed to load metadata from server: " + err.message;
    toast("Could not reach server API. Is app.py running?");
  }

  pollHealth();
  setInterval(pollHealth, 15000);

  // Run initial NFA inspection silently so tab 3 is pre-populated
  runNfaInspector();
}

document.addEventListener("DOMContentLoaded", boot);
