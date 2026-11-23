// MathSnap persistent page.
// - One EventSource; every event just triggers a fetch of canonical /api/state.
// - All model text is inserted with textContent (never innerHTML).
// - This page never navigates itself, except a same-tab reload in dev when
//   the frontend files change.
(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const hotkey = document.body.dataset.hotkey;
  const devReload = document.body.dataset.devReload === 'true';
  const region = document.body.dataset.captureMode === 'region';

  const STATUS_TEXT = {
    connecting: 'Connecting…',
    disconnected: 'Reconnecting…',
    ready: `Ready · press ${hotkey}`,
    capturing: region ? 'Drag around the problem (Esc to cancel)…' : 'Capturing screen…',
    analyzing: 'Analyzing your math problem…',
  };
  const OUTCOME_TITLE = {
    ambiguous: 'More than one problem',
    unreadable: "Couldn't read the problem",
    not_math: 'No math problem found',
    error: 'Something went wrong',
  };

  let renderedLessonId = null;
  let renderedOutcomeId = null;
  let connected = false;
  let fetchSeq = 0;
  let mathjaxFailed = false;
  let newLessonUnseen = false;

  // ---------- MathJax ----------
  function mathjaxReady() {
    return window.MathJax && window.MathJax.startup && window.MathJax.startup.promise;
  }

  function showRawLatex() {
    if (mathjaxFailed) return;
    mathjaxFailed = true;
    document.body.classList.add('no-mathjax');
    $('mathjax-warning').hidden = false;
  }

  const mjScript = $('mathjax-script');
  if (mjScript) mjScript.addEventListener('error', showRawLatex);
  setTimeout(() => { if (!mathjaxReady()) showRawLatex(); }, 10000);

  async function typeset(elements) {
    const els = elements.filter(Boolean);
    if (!els.length || mathjaxFailed) return;
    for (let i = 0; i < 100 && !mathjaxReady() && !mathjaxFailed; i++) {
      await new Promise((r) => setTimeout(r, 100));
    }
    if (!mathjaxReady()) return;
    try {
      await window.MathJax.startup.promise;
      window.MathJax.typesetClear(els);
      await window.MathJax.typesetPromise(els);
    } catch (err) {
      console.warn('MathJax typeset failed', err);
    }
  }

  // ---------- DOM helpers ----------
  function setMath(el, latex, display = true) {
    el.textContent = '';
    if (!latex) return;
    const src = document.createElement('span');
    src.className = 'tex-source';
    src.textContent = display ? `\\[${latex}\\]` : `\\(${latex}\\)`;
    el.appendChild(src);
  }

  function setText(el, text) {
    el.textContent = text || '';
  }

  // ---------- rendering ----------
  function renderStatus(status) {
    const pill = $('status');
    const key = connected ? status : (status === 'connecting' ? 'connecting' : 'disconnected');
    pill.dataset.state = key;
    setText($('status-text'), STATUS_TEXT[key] || STATUS_TEXT.ready);
    const busy = connected && (status === 'capturing' || status === 'analyzing');
    $('progress').hidden = !busy;
    document.title = busy ? 'MathSnap · Analyzing…' : (document.hidden && newLessonUnseen ? 'MathSnap · New lesson' : 'MathSnap');
  }

  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) { newLessonUnseen = false; if (!document.title.includes('Analyzing')) document.title = 'MathSnap'; }
  });

  function renderLesson(job) {
    const lessonEl = $('lesson');
    if (!job || !job.lesson) {
      lessonEl.hidden = true;
      renderedLessonId = null;
      return [];
    }
    lessonEl.hidden = false;
    if (renderedLessonId === job.jobId) return [];
    renderedLessonId = job.jobId;
    const L = job.lesson;

    setText($('problem-text'), L.problemText);
    setMath($('problem-latex'), L.problemLatex);

    const ol = $('steps');
    ol.textContent = '';
    L.steps.forEach((step, i) => {
      const li = document.createElement('li');
      li.className = 'card step';
      const head = document.createElement('div');
      head.className = 'step-head';
      const num = document.createElement('span');
      num.className = 'step-num';
      num.textContent = `Step ${i + 1}`;
      const title = document.createElement('h3');
      title.textContent = step.title;
      head.append(num, title);
      const expl = document.createElement('p');
      expl.className = 'step-expl';
      expl.textContent = step.explanation;
      li.append(head, expl);
      if (step.latex) {
        const m = document.createElement('div');
        m.className = 'math-block';
        setMath(m, step.latex);
        li.appendChild(m);
      }
      ol.appendChild(li);
    });

    setMath($('final-answer'), L.finalAnswerLatex);
    $('tip').hidden = !L.commonMistake;
    setText($('tip-text'), L.commonMistake);

    const shot = $('shot');
    shot.hidden = !job.hasScreenshot;
    shot.open = false;
    $('shot-img').removeAttribute('src');
    shot.dataset.jobId = job.jobId;

    if (document.hidden) newLessonUnseen = true;
    return [lessonEl];
  }

  function renderOutcome(state) {
    const out = state.lastOutcome;
    const box = $('outcome');
    // Show the most recent non-success outcome only if it's newer than the lesson on screen.
    const show = out && (out.status === 'notice' || out.status === 'error') &&
      (!state.lastLesson || out.finishedAt >= state.lastLesson.finishedAt) && out.jobId !== state.lastLesson?.jobId;
    box.hidden = !show;
    $('previous-label').hidden = !(show && state.lastLesson);
    if (!show) { renderedOutcomeId = null; return []; }
    if (renderedOutcomeId === out.jobId) return [];
    renderedOutcomeId = out.jobId;

    const kind = out.status === 'error' ? 'error' : out.errorCode;
    box.dataset.kind = out.status;
    setText($('outcome-title'), OUTCOME_TITLE[kind] || OUTCOME_TITLE.error);
    setText($('outcome-message'), out.message);
    const L = out.lesson;
    const hasTranscription = L && (L.problemText || L.problemLatex);
    $('outcome-transcription').hidden = !hasTranscription;
    setText($('outcome-problem-text'), L ? L.problemText : '');
    setMath($('outcome-problem-latex'), L ? L.problemLatex : '');
    const code = $('outcome-code');
    code.hidden = out.status !== 'error' || !out.errorCode;
    setText(code, out.errorCode ? `Diagnostic code: ${out.errorCode}` : '');
    return [box];
  }

  function render(state) {
    renderStatus(state.status);
    const toTypeset = [...renderLesson(state.lastLesson), ...renderOutcome(state)];
    $('empty').hidden = !!state.lastLesson || !$('outcome').hidden;
    typeset(toTypeset);
  }

  // ---------- networking ----------
  async function refresh() {
    const seq = ++fetchSeq;
    try {
      const res = await fetch('/api/state', { cache: 'no-store' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const state = await res.json();
      if (seq === fetchSeq) render(state);
    } catch (err) {
      console.warn('state fetch failed', err);
    }
  }

  function connect() {
    const es = new EventSource('/api/events');
    const onAny = () => refresh();
    es.addEventListener('open', () => {
      connected = true;
      $('connection-warning').hidden = true;
      refresh(); // re-sync after (re)connect in case events were missed
    });
    es.addEventListener('error', () => {
      connected = false;
      renderStatus('disconnected');
      $('connection-warning').hidden = false;
      // EventSource retries by itself (server sends retry: 3000).
    });
    ['hello', 'status_changed', 'lesson_ready', 'job_failed', 'job_cancelled'].forEach((ev) => es.addEventListener(ev, onAny));
    if (devReload) es.addEventListener('dev_reload', () => location.reload());
  }

  $('shot').addEventListener('toggle', (e) => {
    const shot = e.currentTarget;
    const img = $('shot-img');
    if (shot.open && !img.getAttribute('src') && shot.dataset.jobId) {
      img.src = `/api/jobs/${encodeURIComponent(shot.dataset.jobId)}/screenshot`;
    }
  });

  renderStatus('connecting');
  refresh();
  connect();
})();
