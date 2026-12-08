(() => {
  const run = document.getElementById('batch-run');
  if (run.dataset.done === 'yes') return;

  const url = new URL(run.dataset.url, window.location.href);
  const pause = document.getElementById('run-pause');
  const progress = document.getElementById('run-progress');
  const started = document.getElementById('run-started');
  const finished = document.getElementById('run-finished');
  const status = document.getElementById('run-updates-status');
  const logList = document.getElementById('run-logs');
  const logPanel = logList.parentElement;
  const empty = document.getElementById('run-empty-log');
  const trimmed = document.getElementById('run-trimmed');
  const maxEntries = 500;
  let after = run.dataset.after;
  let timer;
  let pending = false;
  let paused = false;
  let done = false;

  function setText(node, text) {
    if (node.textContent !== text) node.textContent = text;
  }

  function appendLogs(logs) {
    if (!logs.length) return;
    const atEnd = logPanel.scrollHeight - logPanel.scrollTop - logPanel.clientHeight < 8;
    const entries = document.createDocumentFragment();
    for (const log of logs) {
      const entry = document.createElement('li');
      const time = document.createElement('time');
      const repo = document.createElement('strong');
      const message = document.createElement('span');
      time.dateTime = log.logged_at;
      time.textContent = log.logged_at;
      repo.textContent = log.repository;
      message.textContent = log.message;
      entry.append(time, ' ', repo, ' ', message);
      entries.append(entry);
    }
    logList.append(entries);
    empty.hidden = true;
    while (logList.childElementCount > maxEntries) {
      logList.firstElementChild.remove();
      trimmed.hidden = false;
    }
    if (atEnd) logPanel.scrollTop = logPanel.scrollHeight;
  }

  async function poll() {
    if (pending || paused || done) return;
    pending = true;
    let delay = 3000;
    if (!status.textContent) setText(status, 'Memuat pembaruan…');
    try {
      url.searchParams.set('after', after);
      const response = await fetch(url, {
        cache: 'no-store',
        redirect: 'error',
        signal: AbortSignal.timeout(10000),
      });
      if (!response.ok) throw new Error();
      const state = await response.json();
      if (paused) return;

      const { batch, jobs, logs } = state;
      setText(progress, `${batch.status_label} · ${batch.done}/${batch.total} repositori diproses · ${batch.failed} gagal`);
      setText(started, batch.started_at || 'Belum mulai');
      setText(finished, batch.finished_at || 'Belum selesai');
      for (const job of jobs) {
        const cell = document.getElementById(`job-${job.position}`);
        if (cell) setText(cell, job.error ? `${job.status_label}: ${job.error}` : job.status_label);
      }
      appendLogs(logs);
      after = state.after;
      done = Boolean(batch.finished_at) && !state.more_logs;
      if (done) {
        setText(status, 'Semua log telah dimuat.');
        pause.setAttribute('aria-disabled', 'true');
        setText(pause, 'Pembaruan selesai');
      } else {
        setText(status, state.more_logs ? 'Memuat log berikutnya…' : 'Pembaruan otomatis aktif.');
        if (state.more_logs) delay = 1000;
      }
    } catch {
      if (!paused) setText(status, 'Pembaruan gagal. Mencoba lagi dalam 10 detik.');
      delay = 10000;
    } finally {
      pending = false;
      if (!done && !paused) timer = window.setTimeout(poll, delay);
    }
  }

  pause.addEventListener('click', () => {
    if (done) return;
    paused = !paused;
    window.clearTimeout(timer);
    setText(pause, paused ? 'Lanjutkan pembaruan' : 'Jeda pembaruan');
    setText(status, paused ? 'Pembaruan dijeda.' : 'Memuat pembaruan…');
    if (!paused) poll();
  });
  pause.hidden = false;
  poll();
})();
