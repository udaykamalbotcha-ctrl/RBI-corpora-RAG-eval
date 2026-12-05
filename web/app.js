// web/app.js
// Comprehensive client script for the fintech editorial UI

const API_BASE = '/api';
let allPresets = [];

// ---------- Ambient spotlight ----------
const ambient = document.getElementById('ambient');
let mouseX = 0.5, mouseY = 0.5;
function onMouseMove(e) {
  const rect = document.body.getBoundingClientRect();
  mouseX = (e.clientX - rect.left) / rect.width;
  mouseY = (e.clientY - rect.top) / rect.height;
  requestAnimationFrame(updateAmbient);
}
function updateAmbient() {
  ambient.style.setProperty('--mx', `${mouseX * 100}%`);
  ambient.style.setProperty('--my', `${mouseY * 100}%`);
  ambient.style.background = `radial-gradient(circle at var(--mx) var(--my), rgba(255,255,255,0.12), transparent 60%)`;
}
window.addEventListener('mousemove', onMouseMove);

// ---------- UI element refs ----------
const progressEl = document.getElementById('progress-indicator');
const navDots = document.getElementById('navDots');
const skipBtn = document.getElementById('skipBtn');
const launchBtn = document.getElementById('launchBtn');
const launchBtn2 = document.getElementById('launchBtn2');
const backBtn = document.getElementById('backBtn');
const story = document.getElementById('story');
const workspace = document.getElementById('workspace');
const presetContainer = document.getElementById('preset-chips');
const presetHint = document.querySelector('.preset-hint');
const hideSamplesBtn = document.getElementById('hideSamples');
const filterPills = document.querySelectorAll('.filter-pill');
const questionInput = document.getElementById('question');
const charCount = document.getElementById('charCount');
const submitBtn = document.getElementById('submit');
const clearBtn = document.getElementById('clearBtn');
const loadingSkeleton = document.getElementById('loadingSkeleton');
const answerSection = document.getElementById('answer-section');
const answerCard = document.getElementById('answer-card');
const statusPill = document.getElementById('statusPill');
const metricsEl = document.getElementById('metrics');
const scoreFill = document.getElementById('scoreFill');
const scoreLabel = document.getElementById('scoreLabel');
const citationsContainer = document.getElementById('citations');
const errorBanner = document.getElementById('errorBanner');
const toggleCompBtn = document.getElementById('toggleComp');
const comparisonDiv = document.getElementById('comparison');
const gateSlider = document.getElementById('gateSlider');
const gateFill = document.getElementById('gateFill');
const gateResult = document.getElementById('gateResult');
const metricCards = document.querySelectorAll('.metric-card');

// ---------- Helper UI functions ----------
function showError(msg) {
  errorBanner.textContent = msg;
  errorBanner.classList.remove('hidden');
  setTimeout(() => errorBanner.classList.add('hidden'), 8000);
}
function setLoading(is) {
  submitBtn.disabled = is;
  submitBtn.textContent = is ? 'Thinking…' : 'Ask';
  if (is) loadingSkeleton.classList.remove('hidden');
  else loadingSkeleton.classList.add('hidden');
}
function updateCharCount() {
  const len = questionInput.value.length;
  charCount.textContent = `${len}/500`;
  charCount.style.color = len > 500 ? '#F59E0B' : '';
}
questionInput.addEventListener('input', updateCharCount);

// ---------- Navigation & slides ----------
const slides = document.querySelectorAll('.slide');
const totalSlides = slides.length;
function updateNav(activeIdx) {
  const dots = navDots.querySelectorAll('li');
  dots.forEach((d, i) => d.classList.toggle('active', i === activeIdx));
  if (progressEl) progressEl.textContent = `Slide ${activeIdx + 1} of ${totalSlides}`;
}
navDots.querySelectorAll('li').forEach(dot => {
  dot.addEventListener('click', () => {
    const idx = Number(dot.dataset.index);
    slides[idx].scrollIntoView({ behavior: 'smooth' });
  });
});
const slideObserver = new IntersectionObserver(entries => {
  entries.forEach(entry => {
    if (entry.isIntersecting) {
      entry.target.classList.add('active');
      const idx = Array.from(slides).indexOf(entry.target);
      updateNav(idx);
    } else {
      entry.target.classList.remove('active');
    }
  });
}, { threshold: 0.6 });
slides.forEach(s => slideObserver.observe(s));
// Arrow navigation within story
document.addEventListener('keydown', e => {
  if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA') return;
  if (e.key === 'ArrowDown') {
    const cur = document.querySelector('.slide.active');
    const idx = Array.from(slides).indexOf(cur);
    if (idx < totalSlides - 1) slides[idx + 1].scrollIntoView({ behavior: 'smooth' });
  } else if (e.key === 'ArrowUp') {
    const cur = document.querySelector('.slide.active');
    const idx = Array.from(slides).indexOf(cur);
    if (idx > 0) slides[idx - 1].scrollIntoView({ behavior: 'smooth' });
  }
});

// ---------- Card interactions ----------
window.toggleScope = function(card) {
  const scope = card.querySelector('.scope');
  if (!scope) return;
  const hidden = scope.classList.toggle('hidden');
  // hide other scopes
  document.querySelectorAll('.scope').forEach(s => {
    if (s !== scope) s.classList.add('hidden');
  });
};
if (toggleCompBtn) {
  toggleCompBtn.addEventListener('click', () => {
    const hidden = comparisonDiv.classList.toggle('hidden');
    toggleCompBtn.textContent = hidden ? 'Show Comparison' : 'Hide Comparison';
  });
}
// Metric card expand/collapse
metricCards.forEach(card => {
  card.addEventListener('click', () => {
    card.classList.toggle('active');
    const detail = card.querySelector('.metric-detail');
    if (detail) detail.classList.toggle('hidden');
  });
});

// Gate tester
if (gateSlider) {
  const updateGate = () => {
    const val = parseFloat(gateSlider.value);
    gateFill.style.width = `${val * 100}%`;
    gateResult.textContent = val >= 0.52 ? '✅ Passed – answer will be returned' : '🚫 Blocked – abstained';
    gateResult.style.color = val >= 0.52 ? '#10B981' : '#F59E0B';
  };
  gateSlider.addEventListener('input', updateGate);
  updateGate();
}

// ---------- Stage switches ----------
function showWorkspace() {
  story.style.display = 'none';
  workspace.style.display = 'block';
}
function showStory() {
  workspace.style.display = 'none';
  story.style.display = 'block';
}
if (skipBtn) skipBtn.addEventListener('click', showWorkspace);
if (launchBtn) launchBtn.addEventListener('click', showWorkspace);
if (launchBtn2) launchBtn2.addEventListener('click', showWorkspace);
if (backBtn) backBtn.addEventListener('click', showStory);

// ---------- Preset handling ----------
async function loadPresets() {
  try {
    const resp = await fetch(`${API_BASE}/presets`);
    if (!resp.ok) throw new Error(`status ${resp.status}`);
    const data = await resp.json();
    allPresets = data.presets || [];
  } catch (e) {
    showError(`Failed to load presets: ${e.message}`);
  }
}
loadPresets();

function renderPresets(filter) {
  const filtered = allPresets.filter(p => {
    if (filter === 'all') return true;
    const q = p.question.toLowerCase();
    if (filter === 'single') return q.includes('single') || q.includes('clause');
    if (filter === 'multi') return q.includes('multiple') || q.includes('multi');
    if (filter === 'out') return q.includes('out of scope') || q.includes('abstain');
    return true;
  });
  presetContainer.innerHTML = '';
  filtered.forEach(p => {
    const chip = document.createElement('div');
    chip.className = 'chip';
    chip.textContent = p.question.trim();
    chip.title = p.question;
    chip.onclick = async () => {
      questionInput.value = p.question.trim();
      updateCharCount();
      await submitQuery();
    };
    presetContainer.appendChild(chip);
  });
  presetHint.classList.toggle('hidden', filtered.length > 0);
  hideSamplesBtn.classList.toggle('hidden', filtered.length === 0);
}
filterPills.forEach(btn => {
  btn.addEventListener('click', () => {
    filterPills.forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    renderPresets(btn.dataset.filter);
  });
});
if (hideSamplesBtn) {
  hideSamplesBtn.addEventListener('click', () => {
    presetContainer.innerHTML = '';
    hideSamplesBtn.classList.add('hidden');
    presetHint.classList.remove('hidden');
    filterPills.forEach(b => b.classList.remove('active'));
  });
}

// ---------- Query submission ----------
async function submitQuery() {
  const q = questionInput.value.trim();
  if (!q) { showError('Please enter a question.'); return; }
  if (q.length > 500) { showError('Question exceeds 500 characters limit.'); return; }
  setLoading(true);
  const start = performance.now();
  try {
    const resp = await fetch(`${API_BASE}/query`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question: q })
    });
    if (!resp.ok) {
      const txt = await resp.text();
      showError(`Query failed (status ${resp.status}): ${txt}`);
      return;
    }
    const data = await resp.json();
    renderResult(data, performance.now() - start);
  } catch (e) {
    showError(`Network error: ${e.message}`);
  } finally {
    setLoading(false);
  }
}
if (submitBtn) submitBtn.addEventListener('click', submitQuery);
if (clearBtn) clearBtn.addEventListener('click', () => { questionInput.value=''; updateCharCount(); });
// Ctrl/Cmd + Enter shortcut
questionInput.addEventListener('keydown', e => {
  if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
    e.preventDefault();
    submitQuery();
  }
});

function renderResult(res, clientMs) {
  answerSection.style.display = 'block';
  answerCard.textContent = res.answer || '';
  // status pill
  if (res.abstained) {
    statusPill.textContent = 'ABSTAINED – OUT OF SCOPE';
    statusPill.className = 'status-pill abstained';
  } else {
    statusPill.textContent = 'GROUNDED IN RBI TEXT';
    statusPill.className = 'status-pill grounded';
  }
  const thresh = 0.52;
  const topScore = Number(res.top_score);
  const pct = Math.min(100, Math.max(0, topScore * 100));
  scoreFill.style.width = `${pct}%`;
  const label = (res.abstained || topScore < thresh) ? 'ABSTAINED' : 'GROUNDED';
  scoreLabel.textContent = `${label} – ${topScore.toFixed(3)}`;
  scoreLabel.style.color = label === 'GROUNDED' ? '#10B981' : '#F59E0B';
  metricsEl.textContent = `Top score: ${topScore.toFixed(4)} (threshold ${thresh}) • Latency: ${res.latency_ms} ms (client ≈ ${Math.round(clientMs)} ms)`;

  // citations
  citationsContainer.innerHTML = '';
  (res.top_chunks || []).forEach(c => {
    const div = document.createElement('div');
    div.className = 'citation';
    const header = document.createElement('div');
    header.className = 'citation-header';
    const rank = document.createElement('span');
    rank.className = 'citation-rank';
    rank.textContent = `#${c.rank}`;
    const doc = document.createElement('span');
    doc.className = 'citation-doc';
    doc.textContent = c.source_doc || '';
    header.appendChild(rank);
    header.appendChild(doc);
    const score = document.createElement('div');
    score.className = 'citation-score';
    score.textContent = `Score: ${c.score}`;
    const snippet = document.createElement('div');
    snippet.className = 'citation-snippet hidden';
    snippet.textContent = c.snippet || '';
    const toggle = document.createElement('button');
    toggle.className = 'plain';
    toggle.textContent = 'Show snippet';
    toggle.onclick = () => {
      const hidden = snippet.classList.toggle('hidden');
      toggle.textContent = hidden ? 'Show snippet' : 'Hide snippet';
    };
    const copyBtn = document.createElement('button');
    copyBtn.className = 'copy-btn';
    copyBtn.textContent = 'Copy';
    copyBtn.title = 'Copy citation';
    copyBtn.onclick = () => {
      const txt = `Rank ${c.rank}\nClause ${c.clause_number}\nDoc ${c.source_doc}\nScore ${c.score}\nSnippet ${c.snippet}`;
      navigator.clipboard.writeText(txt).then(() => {
        const orig = copyBtn.textContent;
        copyBtn.textContent = 'Copied!';
        setTimeout(() => copyBtn.textContent = orig, 1500);
      }).catch(() => showError('Copy failed'));
    };
    div.appendChild(header);
    div.appendChild(score);
    div.appendChild(toggle);
    div.appendChild(snippet);
    div.appendChild(copyBtn);
    citationsContainer.appendChild(div);
  });
}

// ---------- End of script ----------
