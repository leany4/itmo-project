'use strict';
let runId = location.hash.slice(1), timer;
const el = id => document.getElementById(id);
let profiles = [];
async function api(url, data) {
  const res = await fetch(url, data === undefined ? {} : {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)});
  const value = await res.json();
  if (!res.ok) throw new Error(value.error || 'Ошибка запроса');
  return value;
}
function safeUrl(value) {
  try { const url = new URL(value, location.origin); return ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password ? url.href : null; }
  catch { return null; }
}
function link(text, url) {
  const a = document.createElement('a'); a.textContent = text; a.href = safeUrl(url) || '#'; a.target = '_blank'; a.rel = 'noopener noreferrer'; return a;
}
function modelNote() {
  const profile = profiles.find(p => p.id === el('modelProfile').value);
  el('modelNote').textContent = profile?.configured ? 'Настроен: ' + profile.model : 'Нужно настроить ID модели и API-ключ в окружении сервера.';
}
async function loadModels() {
  try {
    const data = await api('/models'); profiles = data.profiles;
    el('modelProfile').replaceChildren();
    for (const profile of profiles) {
      const option = document.createElement('option'); option.value = profile.id;
      option.textContent = profile.label + (profile.model ? ' · ' + profile.model : '') + (profile.configured ? '' : ' · не настроено');
      el('modelProfile').append(option);
    }
    el('modelProfile').value = data.default; modelNote();
  } catch (error) {el('modelNote').textContent = error.message;}
}
el('modelProfile').onchange = modelNote;
async function refresh() {
  clearTimeout(timer);
  try {
    const state = await api('/runs/' + runId);
    el('run').hidden = false;
    el('permalink').href = '/#' + runId;
    el('status').textContent = {queued:'В очереди', running:'Генерация', completed:'Генерация завершена', failed:'Не удалось завершить'}[state.execution] + (state.current_stage ? ' · ' + state.current_stage : '');
    el('error').textContent = state.error || '';
    const busy = ['queued','running'].includes(state.execution);
    for (const id of ['memes','retry','fromFacts']) el(id).disabled = busy;
    el('reviseForm').querySelector('button').disabled = busy || state.stages.final?.status !== 'current';
    el('review').textContent = 'Готовность: ' + state.editorial + '. Одобрение человека: ' + state.approval + '.';
    el('runModel').textContent = state.model ? 'Модель запуска: ' + state.model.profile + ' · ' + (state.model.model || 'ID не настроен') : 'Модель запуска: прежний совместимый API';
    const result = state.result;
    el('title').textContent = result?.title || '';
    el('speech').textContent = result?.speech || '';
    el('montage').textContent = result ? JSON.stringify(result.montage, null, 2) : '';
    el('facts').textContent = result ? JSON.stringify(result.facts, null, 2) : '';
    el('warnings').textContent = result ? result.warnings.join('\n') : '';
    el('downloads').replaceChildren();
    if (result) for (const [name,url] of Object.entries(result.exports)) el('downloads').append(link(name,url));
    el('memeStatus').textContent = 'Статус: ' + state.meme_status + '. ' + (state.meme_error || '') + (state.selected_meme ? ' Выбран: ' + state.selected_meme.id : '');
    el('candidates').replaceChildren();
    for (const meme of state.candidates) {
      const card = document.createElement('article');
      const title = document.createElement('p'); title.textContent = meme.description + ' · ' + meme.adapter;
      card.append(title);
      const src = meme.local_file ? '/runs/' + runId + '/files/' + meme.local_file : safeUrl(meme.preview_url || meme.asset_url);
      const button = document.createElement('button'); button.textContent = 'Выбрать после просмотра'; button.disabled = true;
      if (src) { const image = document.createElement('img'); image.alt = meme.description; image.referrerPolicy = 'no-referrer'; image.onload = () => {button.disabled = busy;}; image.src = src; card.append(image); }
      card.append(link('Источник',meme.source_url),button);
      button.onclick = () => action('select-meme',{id:meme.id});
      el('candidates').append(card);
    }
    if (busy) timer = setTimeout(refresh, 1500);
  } catch (error) { el('error').textContent = error.message; }
}
async function action(name, data={}) {
  try { el('error').textContent = ''; await api('/runs/' + runId + '/' + name, data); await refresh(); }
  catch(error) {el('error').textContent = error.message;}
}
el('briefForm').onsubmit = async event => {
  event.preventDefault(); const button = event.target.querySelector('button'); button.disabled = true;
  try {
    const data = Object.fromEntries(new FormData(event.target)); data.preserve_hook_verbatim = !!data.preserve_hook_verbatim;
    const state = await api('/runs',data); runId = state.id; location.hash = runId; await refresh();
  } catch(error) {el('error').textContent = error.message;}
  finally {button.disabled = false;}
};
el('reviseForm').onsubmit = event => {event.preventDefault(); action('revise',{feedback:new FormData(event.target).get('feedback')});};
el('retry').onclick = () => action('retry');
el('fromFacts').onclick = () => action('retry',{action:'from_facts', feedback:new FormData(el('reviseForm')).get('feedback') || ''});
el('memes').onclick = () => action('memes');
el('artifacts').onclick = async () => {
  try {const data = await api('/runs/' + runId + '/artifacts'); el('files').replaceChildren(); for(const file of data.files) {const p=document.createElement('p'); p.append(link(file.name,file.url)); el('files').append(p);}}
  catch(error) {el('error').textContent = error.message;}
};
window.addEventListener('hashchange', () => {runId=location.hash.slice(1); if(runId) refresh();});
loadModels();
if(runId) refresh();
