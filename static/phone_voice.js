/* Phone voice: hold to talk -> STT -> agent reply -> spoken answer.
   Text only (textContent); the server already refuses anything that is
   not one of the three fixed proxy routes. */
(function () {
  'use strict';
  var recorder = null, chunks = [], muted = false, goalId = '';
  var audioEl = null;
  function el(id) { return document.getElementById(id); }
  function say(text) { var c = el('pvCaption'); if (c) c.textContent = text || ''; }
  function setState(state) {
    var orb = el('pvOrb');
    if (orb) orb.dataset.state = state;
    var known = { idle: 'Idle', listening: 'Listening…', thinking: 'Thinking…', speaking: 'Speaking…' };
    var s = el('pvStatus');
    if (s) s.textContent = known[state] || state || 'Idle';
  }
  function applyEvent(data) {
    if (!data || typeof data !== 'object') return;
    if (data.state) setState(data.state);
    if (data.caption) say(data.caption);
    if (data.answer) { say(data.answer); }
    if (data.goal_id && data.answer) playAnswer(data.goal_id);
  }
  function connectEvents() {
    try {
      var stream = new EventSource('/api/events');
      stream.addEventListener('tahuti_state', function (ev) {
        var data = {}; try { data = JSON.parse(ev.data || '{}'); } catch (_e) { return; }
        applyEvent(data);
      });
      stream.addEventListener('hello', function () { setState('idle'); });
      stream.onerror = function () { setState('idle'); say('Voice bridge is offline.'); };
    } catch (_e) { say('Events unavailable.'); }
  }
  function upload(blob) {
    setState('thinking'); say('Listening…');
    var form = new FormData();
    form.append('audio', blob, 'take.webm');
    fetch('/api/listen', { method: 'POST', body: form })
      .then(function (r) { return r.ok ? r.json() : Promise.reject(new Error('listen failed')); })
      .then(function (body) {
        say(body.transcript || 'Heard you.');
        if (body.goal_id) goalId = body.goal_id;
      })
      .catch(function () { setState('idle'); say('Could not reach the voice bridge.'); });
  }
  function startMic() {
    if (recorder && recorder.state === 'recording') return;
    var media = navigator.mediaDevices && navigator.mediaDevices.getUserMedia;
    if (!media) { say('Microphone needs HTTPS — open this page through the tailnet link.'); return; }
    media({ audio: true }).then(function (stream) {
      chunks = [];
      try { recorder = new MediaRecorder(stream); } catch (_e) { say('Recorder unavailable.'); return; }
      recorder.ondataavailable = function (e) { if (e && e.data && e.data.size) chunks.push(e.data); };
      recorder.onstop = function () {
        stream.getTracks().forEach(function (t) { t.stop(); });
        upload(new Blob(chunks, { type: 'audio/webm' }));
      };
      recorder.start();
      setState('listening'); say('Listening…');
    }).catch(function () { say('Microphone permission was refused.'); });
  }
  function stopMic() {
    if (recorder && recorder.state === 'recording') recorder.stop();
  }
  function playAnswer(id) {
    setState('speaking');
    stopMic();
    if (audioEl) { audioEl.pause(); }
    audioEl = new Audio('/api/audio/' + id);
    audioEl.muted = muted;
    audioEl.onended = function () { setState('idle'); };
    audioEl.onerror = function () { setState('idle'); };
    audioEl.play().catch(function () { setState('idle'); });
  }
  function toggleMute() {
    muted = !muted;
    if (audioEl) audioEl.muted = muted;
    var b = el('pvMute'); if (b) b.setAttribute('aria-pressed', String(muted));
    say(muted ? 'Muted.' : 'Unmuted.');
  }
  function stopAll() {
    if (audioEl) { audioEl.pause(); audioEl.currentTime = 0; }
    stopMic();
    setState('idle'); say('Stopped.');
  }
  function init() {
    setState('idle');
    say('Hold to talk, or press Space.');
    var talk = el('pvTalk');
    if (talk) {
      talk.addEventListener('pointerdown', function (e) { e.preventDefault(); startMic(); });
      talk.addEventListener('pointerup', stopMic);
      talk.addEventListener('pointerleave', stopMic);
    }
    var mute = el('pvMute'); if (mute) mute.addEventListener('click', toggleMute);
    var stop = el('pvStop'); if (stop) stop.addEventListener('click', stopAll);
    document.addEventListener('keydown', function (e) {
      if (e.code === 'Space' && !e.repeat) { e.preventDefault(); startMic(); }
    });
    document.addEventListener('keyup', function (e) {
      if (e.code === 'Space') { e.preventDefault(); stopMic(); }
    });
    connectEvents();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
